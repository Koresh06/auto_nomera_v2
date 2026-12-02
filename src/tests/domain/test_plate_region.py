import pytest

from src.domain.services.region.plate_region import (
    allowed_plate_regions,
    plate_region_warning,
)

SPB = [78]


def test_allowed_regions_expand_to_whole_subject():
    assert allowed_plate_regions([78]) == {78, 98, 178, 198}
    assert allowed_plate_regions([78, 47]) == {78, 98, 178, 198, 47, 147}


@pytest.mark.parametrize("plate_region", ["78", "98", "178", "198"])
def test_spb_codes_pass_for_spb_channel(plate_region):
    assert plate_region_warning(plate_region, SPB) is None


def test_nonexistent_region_is_flagged():
    warning = plate_region_warning("778", SPB)
    assert warning is not None and "778" in warning and "не существует" in warning


def test_nonexistent_region_flagged_even_without_channel_codes():
    assert plate_region_warning("778", []) is not None


def test_other_subject_region_is_flagged_with_allowed_list():
    warning = plate_region_warning("77", SPB)
    assert warning is not None
    assert "77" in warning and "78, 98, 178, 198" in warning


def test_channel_without_codes_skips_subject_check():
    assert plate_region_warning("77", []) is None


def test_unknown_channel_code_still_allows_itself():
    # Код канала, которого нет в таблице, не должен сам себе давать предупреждение
    # о чужом регионе (но о несуществующем — даёт: таблица тут главнее).
    assert "не относится" not in (plate_region_warning("20", [20]) or "")
