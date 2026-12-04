-- psql -X --set=ON_ERROR_STOP=1 --set=tg_id=523849724 --file=scripts/financial_audit.sql
-- Подключение задаётся оператором. Запускайте на реплике или копии.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';

-- 1. Профиль и действующая подписка
SELECT id, tg_id, username, balance, region_id, created_at, pre_publication_expires_at
FROM users WHERE tg_id = :'tg_id'::bigint;

-- 2. Журнал в порядке фиксации изменений пользователя
SELECT t.*
FROM balance_transactions t JOIN users u ON u.id = t.user_id
WHERE u.tg_id = :'tg_id'::bigint
ORDER BY t.id;

-- 3–4. Ручные операции и автор. NULL у старых записей означает отсутствие сведений.
SELECT t.id, t.created_at, t.user_id, t.kind, t.amount, t.balance_before,
       t.balance_after, t.description, t.region_id, t.request_id, t.admin_id,
       t.admin_tg_id, a.username AS current_admin_username
FROM balance_transactions t LEFT JOIN users a ON a.id = t.admin_id
WHERE t.kind IN ('ADMIN_CREDIT', 'ADMIN_DEBIT')
ORDER BY t.id DESC;

-- 5. Платежи, приобретённые услуги, брони слотов
SELECT p.id, p.external_id, p.method, p.status, p.amount, p.currency, p.purpose,
       p.purpose_id, p.created_at, p.paid_at
FROM payments p JOIN users u ON u.id = p.user_id
WHERE u.tg_id = :'tg_id'::bigint ORDER BY p.id;

SELECT p.id AS publication_id, p.region_id, s.id, s.type, s.status, s.price_paid, s.created_at
FROM publication_services s JOIN publications p ON p.id = s.publication_id
JOIN ads a ON a.id = p.ad_id JOIN users u ON u.id = a.user_id
WHERE u.tg_id = :'tg_id'::bigint ORDER BY s.id;

SELECT s.id, s.region_id, s.slot_day, s.slot_time, s.ad_id, s.created_at
FROM slot_bookings s JOIN users u ON u.id = s.user_id
WHERE u.tg_id = :'tg_id'::bigint ORDER BY s.id;

-- 6. Расхождения между текущим и последним зафиксированным остатком
SELECT u.id, u.tg_id, u.balance, t.id AS last_transaction_id, t.balance_after,
       u.balance - t.balance_after AS unexplained_delta
FROM users u JOIN LATERAL (
    SELECT id, balance_after FROM balance_transactions WHERE user_id = u.id
    ORDER BY id DESC LIMIT 1
) t ON true
WHERE u.balance IS DISTINCT FROM t.balance_after ORDER BY u.id;

-- 7. Разрывы между соседними записями. Первый остаток относится к сверке ниже.
WITH ordered AS (
    SELECT id, user_id, created_at, balance_before, amount, balance_after,
           lag(balance_after) OVER (PARTITION BY user_id ORDER BY id) AS previous_after
    FROM balance_transactions
)
SELECT *, balance_before - previous_after AS unexplained_delta
FROM ordered
WHERE previous_after IS NOT NULL AND balance_before IS DISTINCT FROM previous_after
ORDER BY user_id, id;

-- 8. Ненулевой остаток без истории
SELECT u.id, u.tg_id, u.region_id, u.balance
FROM users u WHERE u.balance <> 0
AND NOT EXISTS (SELECT 1 FROM balance_transactions t WHERE t.user_id = u.id)
ORDER BY u.id;

-- 9. Кандидаты для сверки пополнений. Ранние/импортированные платежи могут
-- предшествовать журналу. Прямая оплата по назначению сама по себе проводки не требует.
SELECT p.id, p.user_id, p.paid_at, p.amount, p.method
FROM payments p
WHERE p.status = 'PAID' AND p.purpose = 'BALANCE_TOPUP'
AND NOT EXISTS (
    SELECT 1 FROM balance_transactions t
    WHERE t.payment_id = p.id AND t.user_id = p.user_id AND t.kind = 'TOPUP'
)
ORDER BY p.id;

-- 10. Повторные записи по одному платежу. Эвристика для старых покупок
-- без идентификатора показывает кандидатов, включая легитимные покупки.
SELECT payment_id, array_agg(id ORDER BY id) AS transaction_ids, count(*)
FROM balance_transactions
WHERE payment_id IS NOT NULL AND kind IN ('TOPUP', 'COMPENSATION')
GROUP BY payment_id HAVING count(*) > 1 ORDER BY payment_id;

WITH candidates AS (
    SELECT id, user_id, kind, amount, created_at,
           lag(id) OVER w AS previous_id, lag(created_at) OVER w AS previous_at
    FROM balance_transactions WHERE request_id IS NULL AND payment_id IS NULL
    WINDOW w AS (PARTITION BY user_id, kind, amount, publication_id, description ORDER BY id)
)
SELECT * FROM candidates WHERE abs(extract(epoch FROM created_at - previous_at)) <= 5
ORDER BY user_id, id;

-- 11. Dry-run начальных остатков: первый наблюдаемый остаток либо баланс
-- на момент снимка, если записей нет. Отдельно показываем последующий разрыв.
-- Кандидат не является платежом, а текущий баланс не меняется.
SELECT u.id, u.tg_id, u.region_id, u.balance AS current_balance,
       first_tx.id AS first_transaction_id, first_tx.created_at AS first_transaction_at,
       coalesce(first_tx.balance_before, u.balance) AS candidate_opening_balance,
       last_tx.balance_after AS last_recorded_balance,
       u.balance - last_tx.balance_after AS closing_gap,
       CASE WHEN first_tx.id IS NULL THEN 'NO_LEDGER' ELSE 'BEFORE_FIRST_ENTRY' END AS evidence
FROM users u
LEFT JOIN LATERAL (
    SELECT id, created_at, balance_before FROM balance_transactions
    WHERE user_id = u.id ORDER BY id LIMIT 1
) first_tx ON true
LEFT JOIN LATERAL (
    SELECT balance_after FROM balance_transactions WHERE user_id = u.id
    ORDER BY id DESC LIMIT 1
) last_tx ON true
WHERE coalesce(first_tx.balance_before, u.balance) <> 0
   OR (last_tx.balance_after IS NOT NULL AND u.balance <> last_tx.balance_after)
ORDER BY u.id;

-- 12. Отдельные начисления и списания каждого администратора
SELECT admin_id, admin_tg_id, region_id, count(*) AS operation_count,
       coalesce(sum(amount) FILTER (WHERE kind = 'ADMIN_CREDIT'), 0) AS credited,
       coalesce(-sum(amount) FILTER (WHERE kind = 'ADMIN_DEBIT'), 0) AS debited
FROM balance_transactions WHERE kind IN ('ADMIN_CREDIT', 'ADMIN_DEBIT')
GROUP BY admin_id, admin_tg_id, region_id
ORDER BY admin_id NULLS LAST, region_id;

ROLLBACK;
