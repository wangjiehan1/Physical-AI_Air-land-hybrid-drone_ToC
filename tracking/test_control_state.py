# Validation checks for the phone control state. No camera, no board, no maix.

from typing import List, Tuple

from control_server import LINK_TIMEOUT_S, FollowState, parse_range


def new_state() -> FollowState:
    return FollowState()


def test_defaults_are_inert() -> None:
    s = new_state()
    assert s.follow_enabled is False, "boots into following"
    assert s.domain == "ground", "boots into air mode"


def test_height_clamps_at_floor() -> None:
    s = new_state()
    s.apply({"height_m": -10.0})
    assert s.height_m == FollowState.HEIGHT_MIN_M, \
        "height %.2f is below the floor" % s.height_m


def test_height_clamps_at_ceiling() -> None:
    s = new_state()
    s.apply({"height_m": 500.0})
    assert s.height_m == FollowState.HEIGHT_MAX_M, \
        "height %.2f is above the ceiling" % s.height_m


def test_height_accepts_a_value_in_range() -> None:
    s = new_state()
    s.apply({"height_m": 2.5})
    assert s.height_m == 2.5, "in-range height was not applied"


def test_height_rejects_non_numbers() -> None:
    for bad in ("3.0", None, [], {}, "abc"):
        s = new_state()
        before = s.height_m
        rejected = s.apply({"height_m": bad})
        assert s.height_m == before, "height changed by %r" % (bad,)
        assert "height_m" in rejected, "%r was not reported rejected" % (bad,)


def test_height_rejects_bool() -> None:
    # bool is a subclass of int, so True would sail through as 1.0m.
    s = new_state()
    before = s.height_m
    s.apply({"height_m": True})
    assert s.height_m == before, "True was coerced to a height"


def test_follow_enabled_rejects_the_string_false() -> None:
    # The regression this file exists for: bool("false") is True, so coercion
    # would turn following ON from a request meant to stop it.
    s = new_state()
    rejected = s.apply({"follow_enabled": "false"})
    assert s.follow_enabled is False, '"false" enabled following'
    assert "follow_enabled" in rejected, '"false" was not reported rejected'


def test_follow_enabled_rejects_non_bools() -> None:
    for bad in (1, 0, "true", "", None, []):
        s = new_state()
        s.apply({"follow_enabled": bad})
        assert s.follow_enabled is False, "%r enabled following" % (bad,)


def test_follow_enabled_accepts_real_bools() -> None:
    s = new_state()
    s.apply({"follow_enabled": True})
    assert s.follow_enabled is True, "True did not enable following"
    s.apply({"follow_enabled": False})
    assert s.follow_enabled is False, "False did not stop following"


def test_unknown_mode_is_ignored() -> None:
    s = new_state()
    rejected = s.apply({"mode": "hover"})
    assert s.mode == "level", "unknown mode was applied"
    assert "mode" in rejected, "unknown mode was not reported rejected"


def test_unknown_domain_is_ignored() -> None:
    s = new_state()
    rejected = s.apply({"domain": "water"})
    assert s.domain == "ground", "unknown domain was applied"
    assert "domain" in rejected, "unknown domain was not reported rejected"


def test_known_mode_and_domain_apply() -> None:
    s = new_state()
    rejected = s.apply({"mode": "pitch", "domain": "air"})
    assert s.mode == "pitch" and s.domain == "air", "valid values not applied"
    assert rejected == [], "valid command reported rejections: %r" % rejected


def test_partial_command_leaves_other_fields_alone() -> None:
    s = new_state()
    s.apply({"mode": "pitch", "height_m": 3.0, "follow_enabled": True})
    s.apply({"domain": "air"})
    assert s.mode == "pitch", "mode was reset by an unrelated command"
    assert s.height_m == 3.0, "height was reset by an unrelated command"
    assert s.follow_enabled is True, "follow was reset by an unrelated command"


def test_empty_command_changes_nothing() -> None:
    s = new_state()
    before = s.snapshot()
    assert s.apply({}) == [], "empty command reported rejections"
    assert s.snapshot() == before, "empty command mutated state"


def test_snapshot_carries_all_command_fields() -> None:
    s = new_state()
    s.apply({"mode": "pitch", "domain": "air", "height_m": 4.0,
             "follow_enabled": True})
    snap = s.snapshot()
    assert snap == {"mode": "pitch", "domain": "air", "height_m": 4.0,
                    "follow_enabled": True}, "snapshot is %r" % (snap,)


def test_to_dict_includes_telemetry() -> None:
    s = new_state()
    s.publish(fps=28.4, tracker_state="LOCKED", error_x=0.12, error_y=-0.03,
              target_present=True)
    d = s.to_dict()
    assert d["fps"] == 28.4 and d["tracker_state"] == "LOCKED", \
        "telemetry missing from to_dict: %r" % (d,)
    assert d["target_present"] is True, "target_present missing"


def test_watchdog_stops_following_when_the_phone_goes_quiet() -> None:
    s = new_state()
    s.apply({"follow_enabled": True})
    s.mark_contact(now_s=0.0)
    assert s.enforce_link_watchdog(now_s=LINK_TIMEOUT_S + 0.1) is True, \
        "watchdog did not trip after the link went stale"
    assert s.follow_enabled is False, "watchdog tripped but follow stayed on"


def test_watchdog_holds_while_contact_is_fresh() -> None:
    s = new_state()
    s.apply({"follow_enabled": True})
    s.mark_contact(now_s=0.0)
    assert s.enforce_link_watchdog(now_s=LINK_TIMEOUT_S - 0.1) is False, \
        "watchdog tripped on a live link"
    assert s.follow_enabled is True, "watchdog stopped a following drone early"


def test_watchdog_is_quiet_when_not_following() -> None:
    s = new_state()
    s.mark_contact(now_s=0.0)
    assert s.enforce_link_watchdog(now_s=9999.0) is False, \
        "watchdog tripped while already stopped"


def test_watchdog_rearms_after_contact() -> None:
    s = new_state()
    s.apply({"follow_enabled": True})
    s.mark_contact(now_s=0.0)
    s.mark_contact(now_s=LINK_TIMEOUT_S)
    assert s.enforce_link_watchdog(now_s=LINK_TIMEOUT_S + 0.1) is False, \
        "fresh contact did not rearm the watchdog"


def test_hud_line_reports_the_current_command() -> None:
    s = new_state()
    s.apply({"mode": "pitch", "domain": "air", "height_m": 2.0,
             "follow_enabled": True})
    line = s.hud_line()
    for token in ("pitch", "air", "2.0", "FOLLOW"):
        assert token in line, "%r missing from HUD line %r" % (token, line)


def test_range_absent_or_malformed_means_whole_file() -> None:
    # None is the "serve a plain 200" signal. Every one of these is a header we
    # are entitled to ignore, and ignoring is always a valid HTTP response.
    for header in (None, "", "items=0-1", "bytes=", "bytes=abc-def",
                   "bytes=0-1,5-6", "bytes=-", "bytes=100"):
        assert parse_range(header, 1000) is None, \
            "%r was parsed as a range" % (header,)


def test_range_parses_an_explicit_span() -> None:
    assert parse_range("bytes=100-199", 1000) == (100, 199), \
        "explicit span parsed as %r" % (parse_range("bytes=100-199", 1000),)


def test_open_ended_range_runs_to_the_last_byte() -> None:
    # This is the resume case: Android Chrome asks for bytes=N- after a drop.
    assert parse_range("bytes=900-", 1000) == (900, 999), \
        "open-ended range parsed as %r" % (parse_range("bytes=900-", 1000),)


def test_suffix_range_counts_back_from_the_end() -> None:
    assert parse_range("bytes=-500", 1000) == (500, 999), \
        "suffix range parsed as %r" % (parse_range("bytes=-500", 1000),)
    assert parse_range("bytes=-5000", 1000) == (0, 999), \
        "an oversized suffix range did not clamp to the file"


def test_range_end_is_clamped_to_the_file() -> None:
    # A phone asking past the end must get the file, not a seek past EOF.
    assert parse_range("bytes=0-99999", 1000) == (0, 999), \
        "end was not clamped: %r" % (parse_range("bytes=0-99999", 1000),)


def test_range_starting_past_the_end_is_refused() -> None:
    assert parse_range("bytes=1000-", 1000) is None, \
        "a start at EOF was accepted"
    assert parse_range("bytes=5000-6000", 1000) is None, \
        "a start past EOF was accepted"


def test_range_on_an_empty_file_is_refused() -> None:
    assert parse_range("bytes=0-", 0) is None, "ranged into an empty file"


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failures: List[Tuple[str, str]] = []
    for fn in tests:
        name = fn.__name__
        try:
            fn()
            print("  PASS  %s" % name)
        except AssertionError as e:
            failures.append((name, str(e)))
            print("  FAIL  %s\n          %s" % (name, e))
    print("\n%d/%d passed" % (len(tests) - len(failures), len(tests)))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
