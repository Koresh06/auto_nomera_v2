"""Track balance adjustment provenance and request identity."""

import sqlalchemy as sa
from alembic import op

revision = "6cf84d2e913b"
down_revision = "a7d3e1f09c42"
branch_labels = None
depends_on = None

TABLE = "balance_transactions"


def upgrade() -> None:
    op.alter_column(
        "publication_services",
        "price_paid",
        existing_type=sa.Integer(),
        type_=sa.Numeric(12, 2),
    )
    op.add_column(
        TABLE,
        sa.Column(
            "balance_before",
            sa.Numeric(13, 2),
            sa.Computed("balance_after - amount"),
            nullable=False,
        ),
    )
    op.add_column(TABLE, sa.Column("admin_id", sa.Integer()))
    op.add_column(TABLE, sa.Column("admin_tg_id", sa.BigInteger()))
    op.add_column(TABLE, sa.Column("request_id", sa.Uuid()))
    op.create_unique_constraint(
        "uq__balance_transactions__request_id", TABLE, ["request_id"]
    )
    op.create_foreign_key(
        "balance_transactions_admin_id_fkey",
        TABLE,
        "users",
        ["admin_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint("balance_transactions_user_id_fkey", TABLE, type_="foreignkey")
    op.create_foreign_key(
        "balance_transactions_user_id_fkey",
        TABLE,
        "users",
        ["user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix__balance_transactions__user_id_id", TABLE, ["user_id", "id"])
    op.create_index("ix__balance_transactions__admin_id", TABLE, ["admin_id"])
    op.create_check_constraint(
        "admin_audit",
        TABLE,
        "(admin_id IS NULL AND admin_tg_id IS NULL AND "
        "(kind NOT IN ('ADMIN_CREDIT', 'ADMIN_DEBIT') OR request_id IS NULL)) "
        "OR (admin_id IS NOT NULL AND admin_tg_id IS NOT NULL AND "
        "request_id IS NOT NULL AND description IS NOT NULL AND "
        "length(btrim(description)) > 0 AND balance_after >= 0 AND "
        "balance_after <> 'NaN'::numeric AND amount <> 'NaN'::numeric AND "
        "((kind = 'ADMIN_CREDIT' AND amount > 0) OR "
        "(kind = 'ADMIN_DEBIT' AND amount < 0)))",
    )

    op.execute("""
        CREATE FUNCTION require_admin_balance_audit() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.kind IN ('ADMIN_CREDIT', 'ADMIN_DEBIT') AND NEW.request_id IS NULL THEN
                RAISE EXCEPTION 'Administrative balance entries require audit metadata'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER require_admin_balance_audit
        BEFORE INSERT ON balance_transactions
        FOR EACH ROW EXECUTE FUNCTION require_admin_balance_audit()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM publication_services WHERE price_paid <> trunc(price_paid)
                OR price_paid NOT BETWEEN -2147483648 AND 2147483647
            ) THEN
                RAISE EXCEPTION 'Downgrade would lose publication service price precision';
            END IF;
        END;
        $$
    """)
    op.alter_column(
        "publication_services",
        "price_paid",
        existing_type=sa.Numeric(12, 2),
        type_=sa.Integer(),
    )
    op.execute("DROP TRIGGER require_admin_balance_audit ON balance_transactions")
    op.execute("DROP FUNCTION require_admin_balance_audit()")
    op.drop_constraint("admin_audit", TABLE, type_="check")
    op.drop_index("ix__balance_transactions__admin_id", table_name=TABLE)
    op.drop_index("ix__balance_transactions__user_id_id", table_name=TABLE)
    op.drop_constraint("balance_transactions_user_id_fkey", TABLE, type_="foreignkey")
    op.create_foreign_key(
        "balance_transactions_user_id_fkey",
        TABLE,
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint("balance_transactions_admin_id_fkey", TABLE, type_="foreignkey")
    op.drop_constraint("uq__balance_transactions__request_id", TABLE, type_="unique")
    for column in ("request_id", "admin_tg_id", "admin_id", "balance_before"):
        op.drop_column(TABLE, column)
