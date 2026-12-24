"""Source-defined defaults with explicit validation and migration-ready serialization."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Mapping

from .contracts import CollisionPolicy, SourceMode, TransferMode


class SettingsValidationError(ValueError):
    pass


@dataclass(frozen=True)
class CullingSettings:
    schema_version: int = 2
    blur_sensitivity: int = 67
    eye_sensitivity: int = 67
    duplicate_sensitivity: int = 50
    keep_policy: str = "PERCENT"
    keep_count: int = 3
    keep_percent: int = 30
    tilt_enabled: bool = False
    intentional_tilt_deg: float = 10.0
    down_pose_deg: float = 12.0
    dark_warning_enabled: bool = False
    source_mode: SourceMode = SourceMode.JPG_PLUS_RAW
    source_file_type_preference: str = "raw"
    recursive_scan: bool = True
    transfer_mode: TransferMode = TransferMode.COPY
    destination_root: Path | None = None
    output_keep_template: str = "{tên gốc} da loc"
    output_reject_template: str = "{tên gốc} loi"
    collision_policy: CollisionPolicy = CollisionPolicy.RENAME_NEW
    learn_preferences: bool = True
    use_gpu: bool = False
    worker_count: int = 0
    show_face_boxes: bool = True
    allow_pair_keep_both: bool = False
    transfer_target: str = "KEEP"
    workflow_version: int = 2
    minimum_eye_openness: float = .13
    studio_pitch_deg: float | None = None
    decision_policy: dict | None = None


def _require_integer(name: str, value: Any, lo: int, hi: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise SettingsValidationError(f"INVALID_SETTING:{name}:range={lo}..{hi}")


def _require_bool(name: str, value: Any) -> None:
    if not isinstance(value, bool):
        raise SettingsValidationError(f"INVALID_SETTING:{name}:boolean")


def validate_settings(raw: Mapping[str, Any]) -> CullingSettings:
    if not isinstance(raw, Mapping):
        raise SettingsValidationError("INVALID_SETTINGS_PAYLOAD")
    allowed = {f.name for f in fields(CullingSettings)}
    extra = set(raw) - allowed
    if extra:
        raise SettingsValidationError("UNKNOWN_SETTINGS:" + ",".join(sorted(extra)))
    data = asdict(CullingSettings())
    data.update(raw)
    for name, enum in (
        ("source_mode", SourceMode),
        ("transfer_mode", TransferMode),
        ("collision_policy", CollisionPolicy),
    ):
        try:
            data[name] = enum(data[name])
        except (ValueError, TypeError) as exc:
            raise SettingsValidationError(f"INVALID_SETTING:{name}") from exc

    _require_integer("schema_version", data["schema_version"], 2, 2)
    _require_integer("workflow_version", data["workflow_version"], 2, 3)
    for name in ("blur_sensitivity", "eye_sensitivity", "duplicate_sensitivity"):
        _require_integer(name, data[name], 0, 100)
    threshold = data["minimum_eye_openness"]
    if type(threshold) not in (int, float) or not .04 <= threshold <= .35:
        raise SettingsValidationError("INVALID_SETTING:minimum_eye_openness:range=.04...35")
    data["minimum_eye_openness"] = float(threshold)
    pitch = data["studio_pitch_deg"]
    if pitch is not None and (type(pitch) not in (int, float) or not 5 <= pitch <= 40):
        raise SettingsValidationError("INVALID_SETTING:studio_pitch_deg")
    if data["transfer_target"] not in ("KEEP", "REJECT"):
        raise SettingsValidationError("INVALID_SETTING:transfer_target")
    if data["keep_policy"] not in ("COUNT", "PERCENT"):
        raise SettingsValidationError("INVALID_SETTING:keep_policy")
    _require_integer("keep_count", data["keep_count"], 1, 10)
    _require_integer("keep_percent", data["keep_percent"], 10, 100)
    if data["keep_percent"] % 10:
        raise SettingsValidationError("INVALID_SETTING:keep_percent:step10")
    _require_integer("worker_count", data["worker_count"], 0, 128)
    for name in (
        "tilt_enabled", "dark_warning_enabled", "recursive_scan",
        "learn_preferences", "use_gpu", "show_face_boxes", "allow_pair_keep_both",
    ):
        _require_bool(name, data[name])
    for name in ("intentional_tilt_deg", "down_pose_deg"):
        if isinstance(data[name], bool) or not isinstance(data[name], (int, float)):
            raise SettingsValidationError("INVALID_SETTING:" + name)
        lo, hi = (0, 90) if name == "intentional_tilt_deg" else (8, 20)
        if not lo <= float(data[name]) <= hi:
            raise SettingsValidationError(f"INVALID_SETTING:{name}:range={lo}..{hi}")
        data[name] = float(data[name])
    if data["source_file_type_preference"] not in ("raw", "jpg"):
        raise SettingsValidationError("INVALID_SETTING:source_file_type_preference")
    destination = data["destination_root"]
    if destination is not None:
        if not isinstance(destination, (str, Path)):
            raise SettingsValidationError("INVALID_SETTING:destination_root")
        destination = Path(destination)
        if not destination.is_absolute():
            raise SettingsValidationError("INVALID_SETTING:destination_root:absolute_required")
        data["destination_root"] = destination
    for name in ("output_keep_template", "output_reject_template"):
        value = data[name]
        if (not isinstance(value, str) or "{tên gốc}" not in value
                or any(char in value for char in "\\/:*?\"<>|")
                or ".." in value):
            raise SettingsValidationError("INVALID_SETTING:" + name)
    policy = data["decision_policy"]
    if policy is not None:
        validate_decision_policy(policy)
        if policy.get("delivery_selector_version") in (2, 3, 4) and data["workflow_version"] != 3:
            raise SettingsValidationError("INVALID_SETTING:shoot_workflow")
    return CullingSettings(**data)


DELIVERY_DEFAULTS = {
    "enabled": True, "solo_cap": 5, "duo_cap": 3, "group_scene_cap": 1,
    "context_gap_s": 30, "context_max_span_s": 180,
    "target_min_percent": 25, "target_max_percent": 30,
}


def validate_delivery_options(options: Mapping[str, Any]) -> None:
    if not isinstance(options, Mapping) or set(options) != set(DELIVERY_DEFAULTS):
        raise SettingsValidationError("INVALID_SETTING:delivery_options")
    _require_bool("delivery.enabled", options["enabled"])
    for name, lo, hi in (
        ("solo_cap", 2, 10), ("duo_cap", 1, 10), ("group_scene_cap", 1, 10),
        ("context_gap_s", 5, 90), ("context_max_span_s", 30, 600),
        ("target_min_percent", 1, 100), ("target_max_percent", 1, 100),
    ):
        _require_integer("delivery." + name, options[name], lo, hi)
    if (options["solo_cap"] <= options["duo_cap"]
            or options["context_max_span_s"] < options["context_gap_s"]
            or options["target_min_percent"] > options["target_max_percent"]):
        raise SettingsValidationError("INVALID_SETTING:delivery_order")


# R2 uses a separate namespace; V1 limits and defaults above remain frozen.
SHOOT_DEFAULTS = {
    "enabled": True, "solo_cap": 1, "duo_cap": 2, "group_cap": 1, "static_cap": 1,
    "context_gap_s": 30, "context_max_span_s": 180,
}


def validate_shoot_options(options: Mapping[str, Any]) -> None:
    if not isinstance(options, Mapping) or set(options) != set(SHOOT_DEFAULTS):
        raise SettingsValidationError("INVALID_SETTING:shoot_options")
    _require_bool("shoot.enabled", options["enabled"])
    for name in ("solo_cap", "duo_cap", "group_cap", "static_cap"):
        _require_integer("shoot." + name, options[name], 1, 10)
    _require_integer("shoot.context_gap_s", options["context_gap_s"], 5, 90)
    _require_integer("shoot.context_max_span_s", options["context_max_span_s"], 30, 600)
    if options["context_max_span_s"] < options["context_gap_s"]:
        raise SettingsValidationError("INVALID_SETTING:shoot_order")


# v11.8 keep budget (plan 2026-12-08-otis-v11-8-keep-budget, PD-09). Separate namespace;
# SHOOT_DEFAULTS / DELIVERY_DEFAULTS above stay frozen.
KEEP_BUDGET_DEFAULTS = {
    "enabled": True, "per_series_cap": 2, "target_min_percent": 25, "target_max_percent": 30,
    "series_gap_s": 45, "series_max_span_s": 180,
}


# v11.11 keep budget v2 (plan 2026-12-08-otis-v11-11-keep-budget-similarity, PD-05): no series
# options; reserves are decided by similarity. v1 snapshots keep the shape above.
KEEP_BUDGET_DEFAULTS_V2 = {"version": 2, "enabled": True, "target_max_percent": 30, "target_min_percent": 25}
# v11.12 keep budget v3 (plan 2026-12-08-otis-v11-12-posed-session-budget, PD-09): same shape as v2;
# the posed-session constants are internal (PD-05), not settings.
KEEP_BUDGET_DEFAULTS_V3 = {"version": 3, "enabled": True, "target_max_percent": 30, "target_min_percent": 25}
# v11.14 keep budget v4 (plan 2026-12-09-otis-v11-14-session-cap-setting, PD-01): v3 plus the
# posed-session cap as a setting (1-20, default 6 = the v11.12 constant). Algorithm stays v3.
KEEP_BUDGET_DEFAULTS_V4 = dict(KEEP_BUDGET_DEFAULTS_V3, version=4, session_cap=6)
# v11.15 keep budget v5 (plan 2026-12-09-otis-v11-15-series-dedupe, PD-01): series pass
# (culling/keep_series.py); series_cap 1-5. Ceiling and lower mark are warnings only (PD-06).
KEEP_BUDGET_DEFAULTS_V5 = dict(KEEP_BUDGET_DEFAULTS_V3, version=5, series_cap=2)
# v11.16 keep budget v6 (plan 2026-12-09-otis-v11-16-pose-dedupe, PD-01): v5 series, then one keep per
# pose/framing (pose_cap 1-3); moment rule scope "series" (as v5) or "pose"; landscape/portrait apart.
MOMENT_SCOPES = ("series", "pose")
KEEP_BUDGET_DEFAULTS_V6 = dict(KEEP_BUDGET_DEFAULTS_V3, version=6, pose_cap=1, moment_scope="series",
                               keep_orientations=True)
# v11.17 keep budget v7 (plan 2026-12-09-otis-v11-17-decor-layout, PD-01): v6 + decor photos (no people)
# split by whole-frame layout.
KEEP_BUDGET_DEFAULTS_V7 = dict(KEEP_BUDGET_DEFAULTS_V6, version=7, decor_layout=True)
# v11.19 keep budget v8 (plan 2026-12-09-otis-v11-19-fit-and-modes, T1): v7 + hard fit of the Đạt
# count. fit_mode "content" = as v7 (default, PD-F1); "percent" / "count" add reserves or push keeps
# to reserve until the target. fit_absolute also allows dropping a series' last keep (OD-3).
FIT_MODES = ("content", "percent", "count")
KEEP_BUDGET_DEFAULTS_V8 = dict(KEEP_BUDGET_DEFAULTS_V7, version=8, fit_mode="content", fit_percent=25,
                               fit_count=300, fit_absolute=False)


KEEP_BUDGET_DEFAULTS_V9 = dict(KEEP_BUDGET_DEFAULTS_V8, version=9, fit_mode="range")


def validate_keep_budget_options(options: Mapping[str, Any]) -> None:
    if isinstance(options, Mapping) and "version" in options:
        version = options["version"]
        shape = ({4: KEEP_BUDGET_DEFAULTS_V4, 5: KEEP_BUDGET_DEFAULTS_V5, 6: KEEP_BUDGET_DEFAULTS_V6,
                  7: KEEP_BUDGET_DEFAULTS_V7, 8: KEEP_BUDGET_DEFAULTS_V8, 9: KEEP_BUDGET_DEFAULTS_V9}.get(
                     version, KEEP_BUDGET_DEFAULTS_V2) if type(version) is int else KEEP_BUDGET_DEFAULTS_V2)
        if (set(options) != set(shape) or type(version) is not int or version not in (2, 3, 4, 5, 6, 7, 8, 9)):
            raise SettingsValidationError("INVALID_SETTING:keep_budget")
        if version == 4:
            _require_integer("keep_budget.session_cap", options["session_cap"], 1, 20)
        if version == 5:
            _require_integer("keep_budget.series_cap", options["series_cap"], 1, 5)
        if version in (7, 8, 9):
            _require_bool("keep_budget.decor_layout", options["decor_layout"])
        if version in (8, 9):
            if type(options["fit_mode"]) is not str or options["fit_mode"] not in (FIT_MODES + ("range",) if version == 9 else FIT_MODES):
                raise SettingsValidationError("INVALID_SETTING:keep_budget.fit_mode")
            if options["fit_mode"] == "range" and (
                    options["fit_absolute"] or options["target_min_percent"] != 25
                    or options["target_max_percent"] != 30):
                raise SettingsValidationError("INVALID_SETTING:keep_budget.range")
            _require_integer("keep_budget.fit_percent", options["fit_percent"], 5, 100)
            _require_integer("keep_budget.fit_count", options["fit_count"], 1, 50000)
            _require_bool("keep_budget.fit_absolute", options["fit_absolute"])
        if version in (6, 7, 8, 9):
            _require_integer("keep_budget.pose_cap", options["pose_cap"], 1, 3)
            _require_bool("keep_budget.keep_orientations", options["keep_orientations"])
            if options["moment_scope"] not in MOMENT_SCOPES or type(options["moment_scope"]) is not str:
                raise SettingsValidationError("INVALID_SETTING:keep_budget.moment_scope")
        _require_bool("keep_budget.enabled", options["enabled"])
        _require_integer("keep_budget.target_max_percent", options["target_max_percent"], 5, 100)
        _require_integer("keep_budget.target_min_percent", options["target_min_percent"], 1, 100)
        if options["target_min_percent"] > options["target_max_percent"]:
            raise SettingsValidationError("INVALID_SETTING:keep_budget_order")
        return
    if not isinstance(options, Mapping) or set(options) != set(KEEP_BUDGET_DEFAULTS):
        raise SettingsValidationError("INVALID_SETTING:keep_budget")
    _require_bool("keep_budget.enabled", options["enabled"])
    _require_integer("keep_budget.per_series_cap", options["per_series_cap"], 1, 10)
    _require_integer("keep_budget.target_max_percent", options["target_max_percent"], 5, 100)
    _require_integer("keep_budget.target_min_percent", options["target_min_percent"], 1, 100)
    _require_integer("keep_budget.series_gap_s", options["series_gap_s"], 10, 180)
    _require_integer("keep_budget.series_max_span_s", options["series_max_span_s"], 30, 900)
    if (options["target_min_percent"] > options["target_max_percent"]
            or options["series_max_span_s"] < options["series_gap_s"]):
        raise SettingsValidationError("INVALID_SETTING:keep_budget_order")


def validate_decision_policy(policy: Mapping[str, Any]) -> None:
    from ..otis_profiles import ALL_MODES, RULES, rule_actions

    if (not isinstance(policy, Mapping) or policy.get("mode") not in ALL_MODES
            or not all(isinstance(policy.get(k), str) and policy[k] for k in ("name", "id"))
            or type(policy.get("version")) is not int or policy["version"] < 0
            or not isinstance(policy.get("rules"), dict) or not isinstance(policy.get("params"), dict)):
        raise SettingsValidationError("INVALID_SETTING:decision_policy")
    version = policy.get("policy_version", 0)
    if type(version) is not int or version not in (0, 1):
        raise SettingsValidationError("INVALID_SETTING:policy_version")
    variant = policy.get("variant_policy_version", 0)
    if type(variant) is not int or variant not in (0, 1) or variant > version:
        raise SettingsValidationError("INVALID_SETTING:variant_policy_version")
    recipe = policy.get("less_review_policy_version", 0)
    if type(recipe) is not int or recipe not in (0, 1) or recipe > version:
        raise SettingsValidationError("INVALID_SETTING:less_review_policy_version")
    v9 = policy.get("v9_recipe_version", 0)
    if type(v9) is not int or v9 not in (0, 1) or v9 > version or (v9 and variant):
        raise SettingsValidationError("INVALID_SETTING:v9_recipe_version")
    delivery_version = policy.get("delivery_context_version", 0)
    if type(delivery_version) is not int or delivery_version not in (0, 1):
        raise SettingsValidationError("INVALID_SETTING:delivery_context_version")
    if delivery_version:
        if (version != 1 or variant != 0 or recipe != 1
                or policy["id"] != "otis" or policy["mode"] != "less_review"):
            raise SettingsValidationError("INVALID_SETTING:delivery_scope")
        validate_delivery_options(policy.get("delivery_options"))
    elif "delivery_options" in policy:
        raise SettingsValidationError("INVALID_SETTING:delivery_context_version")
    if "delivery_selector_version" in policy:
        selector = policy["delivery_selector_version"]
        if (type(selector) is not int or selector not in (2, 3, 4) or delivery_version != 1
                or policy["id"] != "otis" or policy["mode"] != "less_review"
                or version != 1 or variant != 0 or recipe != 1 or policy["version"] < 1):
            raise SettingsValidationError("INVALID_SETTING:shoot_scope")
        validate_shoot_options(policy.get("shoot_options"))
        if policy["shoot_options"]["enabled"] is not policy["delivery_options"]["enabled"]:
            raise SettingsValidationError("INVALID_SETTING:shoot_enabled_mirror")
    elif "shoot_options" in policy:
        raise SettingsValidationError("INVALID_SETTING:delivery_selector_version")
    if "cautious_review_version" in policy:   # v11.19 T2: only the factory Ít duyệt pipeline
        if (type(policy["cautious_review_version"]) is not int or policy["cautious_review_version"] != 1
                or policy.get("delivery_selector_version") != 4):
            raise SettingsValidationError("INVALID_SETTING:cautious_review_version")
    if "keep_budget" in policy:
        if policy.get("delivery_selector_version") != 4:
            raise SettingsValidationError("INVALID_SETTING:keep_budget_scope")
        validate_keep_budget_options(policy["keep_budget"])
    cap = policy.get("compact_shoot_cap", 2)
    if type(cap) is not int or cap not in (1, 2):
        raise SettingsValidationError("INVALID_SETTING:compact_shoot_cap")
    if "quota_strategy" in policy and policy["quota_strategy"] not in ("hard", "soft", "none"):
        raise SettingsValidationError("INVALID_SETTING:quota_strategy")
    for code, rule in policy["rules"].items():
        if code not in RULES or not isinstance(rule, dict):
            raise SettingsValidationError(f"INVALID_SETTING:decision_rule:{code}")
        action = rule.get("action")
        # V5 allowed saving this option on a legacy gu. Its evaluator still
        # enforces the confirmed-evidence guard and never rejects from it.
        legacy_edge = version == 0 and code == "EDGE_INTRUDER" and action == "reject"
        if (type(rule.get("enabled")) is not bool
                or (action not in rule_actions(code, version) and not legacy_edge)
                or rule.get("fallback") not in ("keep", "review", "technical")):
            raise SettingsValidationError(f"INVALID_SETTING:decision_rule:{code}")

    params = policy["params"]
    for name, lo, hi in (
        ("eye_sensitivity", 0, 100), ("blur_sensitivity", 0, 100),
        ("duplicate_sensitivity", 0, 100), ("dark_pixel_level", 0, 255),
        ("cluster_min", 2, 12), ("review_quota_percent", 5, 15),
    ):
        if name in params:
            _require_integer(name, params[name], lo, hi)
    for name, lo, hi in (
        ("minimum_eye_openness", .04, .35), ("intentional_tilt_deg", 0, 90),
        ("dark_fraction", 0, 1), ("cluster_gap", .5, 10),
        ("burst_gap_s", 1, 4), ("edge_reject_min_area", .01, 1),
    ):
        if name in params:
            value = params[name]
            if type(value) not in (int, float) or not lo <= value <= hi:
                raise SettingsValidationError(f"INVALID_SETTING:{name}:range={lo}..{hi}")
    for name in ("tilt_enabled", "dark_warning_enabled", "keep_wide_and_close",
                 "allow_group_turned_away", "allow_posed_closed_eyes"):
        if name in params:
            _require_bool(name, params[name])
    for name, choices in (
        ("scene_intent", ("natural", "posed", "group_camera")),
        ("moment_style", ("off", "strict", "balanced", "compact")),
        ("subject_scope", ("primary", "all")), ("representative", ("quality", "first")),
    ):
        if name in params and params[name] not in choices:
            raise SettingsValidationError(f"INVALID_SETTING:{name}")


def serialize_settings(settings: CullingSettings) -> dict[str, Any]:
    result = asdict(settings)
    for key in ("source_mode", "transfer_mode", "collision_policy"):
        result[key] = result[key].value
    if result["destination_root"] is not None:
        result["destination_root"] = str(result["destination_root"])
    return result
