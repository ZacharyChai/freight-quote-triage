"""Tests for the three tools the model calls."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import core  # noqa: E402


class TestDutyRate:
    def test_finds_rate_from_six_digit_code(self):
        result = core.lookup_duty_rate("6109.10.00", "US")
        assert result["found"] is True
        assert result["hs4"] == "6109"
        assert result["duty_rate_pct"] == 16.5

    def test_eu_member_maps_to_eu_zone(self):
        assert core.lookup_duty_rate("6109", "NL")["destination"] == "EU"
        assert core.lookup_duty_rate("6109", "DE")["duty_rate_pct"] == 12.0

    def test_unknown_heading_reports_not_found_rather_than_guessing(self):
        result = core.lookup_duty_rate("9999", "US")
        assert result["found"] is False
        assert result["duty_rate_pct"] is None

    def test_short_code_is_rejected(self):
        with pytest.raises(core.ToolError):
            core.lookup_duty_rate("61", "US")


class TestLaneCoverage:
    def test_served_corridor(self):
        result = core.check_lane_coverage("Shenzhen", "Los Angeles")
        assert result["covered"] is True
        assert {o["mode"] for o in result["options"]} == {"ocean_lcl", "air"}

    def test_ambiguous_origin_is_not_covered(self):
        result = core.check_lane_coverage("Springfield", "Chicago")
        assert result["covered"] is False
        assert result["reason"] == "ambiguous_place"

    def test_unknown_place_is_distinguished_from_unserved_lane(self):
        assert core.check_lane_coverage("Atlantis", "Chicago")["reason"] == "unknown_place"
        assert core.check_lane_coverage("Shanghai", "Toronto")["reason"] == "lane_not_served"

    def test_eu_member_ports_share_a_zone(self):
        assert core.check_lane_coverage("Shenzhen", "Rotterdam")["covered"] is True
        assert core.check_lane_coverage("Shenzhen", "Hamburg")["covered"] is True


class TestLandedCost:
    def lane(self, origin="Shenzhen", destination="Los Angeles", mode="ocean_lcl"):
        coverage = core.check_lane_coverage(origin, destination)
        option = next(o for o in coverage["options"] if o["mode"] == mode)
        return dict(option, dest_country=coverage["destination"]["country"])

    def test_freight_respects_minimum_charge(self):
        result = core.estimate_landed_cost(10, 5000, 0, self.lane())
        assert result["freight_usd"] == 285.0  # 10kg * 1.85 is below the minimum

    def test_duty_is_applied_on_value(self):
        result = core.estimate_landed_cost(1000, 20000, 16.5, self.lane())
        assert result["duty_usd"] == pytest.approx(3300.0)

    def test_us_ocean_shipment_carries_mpf_and_hmf(self):
        labels = {l["label"] for l in core.estimate_landed_cost(1000, 20000, 5, self.lane())["breakdown"]}
        assert "us_merchandise_processing_fee" in labels
        assert "us_harbor_maintenance_fee" in labels

    def test_air_shipment_has_no_harbor_fee(self):
        lane = self.lane(mode="air")
        labels = {l["label"] for l in core.estimate_landed_cost(100, 20000, 5, lane)["breakdown"]}
        assert "us_harbor_maintenance_fee" not in labels

    def test_mpf_is_capped(self):
        result = core.estimate_landed_cost(1000, 5_000_000, 0, self.lane())
        mpf = next(l for l in result["breakdown"] if l["label"] == "us_merchandise_processing_fee")
        assert mpf["amount_usd"] == pytest.approx(634.62)

    def test_ddp_moves_duty_and_clearance_off_the_buyer(self):
        result = core.estimate_landed_cost(1000, 20000, 16.5, self.lane(), incoterm="DDP")
        assert result["duty_usd"] == 0.0
        labels = {l["label"] for l in result["breakdown"]}
        assert "customs_brokerage" not in labels

    def test_exw_adds_origin_handling(self):
        labels = {l["label"] for l in core.estimate_landed_cost(1000, 20000, 0, self.lane(), "EXW")["breakdown"]}
        assert "origin_handling_exw" in labels

    def test_eu_destination_reports_recoverable_vat_separately(self):
        lane = self.lane("Shenzhen", "Rotterdam")
        result = core.estimate_landed_cost(1000, 20000, 6.5, lane)
        assert result["recoverable_vat_usd"] > 0
        # VAT is recoverable, so it must not inflate the headline landed cost.
        assert result["landed_cost_usd"] < 20000 + result["recoverable_vat_usd"] + 5000

    def test_rejects_nonpositive_weight(self):
        with pytest.raises(core.ToolError):
            core.estimate_landed_cost(0, 1000, 0, self.lane())
