"""Named per-user decision profiles. Runs own a complete detached snapshot."""
from copy import deepcopy
from dataclasses import replace
import json
from uuid import uuid4

from .storage.transactions import atomic_write

FACTORY = "otis"
# v11.19 T2 (OD-2a): "Tự động" is merged into Ít duyệt and no longer offered; old runs and Gu
# with mode "automatic" still open and refilter with their own rules (label kept below).
MODES = {"less_review": "Ít duyệt", "cautious": "Thận trọng"}
MODE_LABELS = {"automatic": "Tự động", **MODES, "standard": "Lọc tiêu chuẩn"}
# v11.19 T2: the factory Thận trọng runs the Ít duyệt pipeline (snapshot mode "less_review", so
# every Ít duyệt gate and proof applies) and differs only in the final step (core.policy_disposition).
CAUTIOUS_REVIEW_VERSION = 1
ALL_MODES = ("automatic", "less_review", "cautious", "standard")
ACTIONS = {"keep": "Giữ có cảnh báo", "review": "Cần duyệt", "reject": "Bỏ tự động",
           "technical": "Chưa đo được"}
RULES = {
    "EYE_UNCERTAIN": "Mắt chưa chắc / hai phép đo bất đồng",
    "HEAD_DOWN_EYE": "Cúi đầu / nheo mắt",
    "EYES_CLOSED": "Hai mắt nhắm rõ",
    "BLUR": "Mờ mặt chủ thể", "BLUR_SUSPECTED_GLOBAL": "Nghi mờ toàn khung",
    "DARK_IMAGE": "Ảnh tối", "TILT_WARNING": "Khung nghiêng",
    "AWAY_FROM_CAMERA": "Hướng nhìn lệch", "FACE_REGION_UNCERTAIN": "Mặt nghi bị che",
    "FACE_NOT_VISIBLE": "Có người, chưa thấy mặt", "POSSIBLE_OUTSIDER": "Người tách cụm chính",
    "SIMILAR_REVIEW": "Ảnh tương tự chưa chắc trùng",
    "CONFIRMED_DUPLICATE": "Tấm phụ của bộ trùng xác nhận",
    "SAME_MOMENT": "Ảnh dư của cùng khoảnh khắc",
    "FACE_CHECK_UNAVAILABLE": "Bộ đo mặt / mắt bị lỗi",
    "MOTION_BLUR": "Rung / nhòe chuyển động",
    "TURNED_AWAY": "Quay lưng / quay ngang trong ảnh nhóm",
    "EVIDENCE_UNKNOWN": "Chủ thể chưa đủ bằng chứng đo",
    "EDGE_INTRUDER": "Người hoặc tay lọt mép khung",
}
LEGACY_REJECTABLE = {"EYES_CLOSED", "BLUR", "POSSIBLE_OUTSIDER", "MOTION_BLUR", "DARK_IMAGE"}
REJECTABLE = LEGACY_REJECTABLE | {"EDGE_INTRUDER"}
PARAMS = {
    "minimum_eye_openness": .13, "eye_sensitivity": 67, "blur_sensitivity": 67,
    "duplicate_sensitivity": 50, "intentional_tilt_deg": 10., "tilt_enabled": False,
    "dark_warning_enabled": True, "dark_fraction": .85, "dark_pixel_level": 30,
    "cluster_min": 2, "cluster_gap": 2.5, "scene_intent": "natural",
    "moment_style": "balanced",
    "subject_scope": "primary", "representative": "quality",
    "review_quota_percent": 10, "burst_gap_s": 2.0, "keep_wide_and_close": False,
    "allow_group_turned_away": True, "allow_posed_closed_eyes": True,
    "edge_reject_min_area": .03,
}


def policy_schema(policy):
    # Profile revision is a concurrency token, not the policy schema.
    return 1 if policy and policy.get("policy_version") == 1 and policy.get("version", 0) >= 1 else 0


def less_review_v7(policy):
    recipe = (policy or {}).get("less_review_policy_version", 0)
    return type(recipe) is int and recipe == 1 and policy_schema(policy) == 1 and policy.get("mode") == "less_review"


def mode_key(policy):
    """The mode the photographer chose: aligned Thận trọng is stored as an Ít duyệt snapshot."""
    policy = policy or {}
    return "cautious" if policy.get("cautious_review_version") == CAUTIOUS_REVIEW_VERSION else policy.get("mode")


def compact_cap(policy):
    """Read a run/Gu/episode cap; old V9 snapshots without it mean two."""
    value = (policy or {}).get("compact_shoot_cap", 2)
    if type(value) is not int or value not in (1, 2):
        raise ValueError("INVALID_SETTING:compact_shoot_cap")
    return value


def delivery_options(policy):
    """Historical snapshots without an explicit recipe never acquire Phase 2."""
    if (policy and policy.get("id") == FACTORY and policy.get("mode") == "less_review"
            and policy.get("delivery_context_version") == 1 and less_review_v7(policy)
            and policy.get("variant_policy_version", 0) == 0):
        from .domain.settings import validate_delivery_options
        options = policy.get("delivery_options")
        validate_delivery_options(options)
        return options
    return None


def delivery_selector_version(policy):
    if policy is None or "delivery_selector_version" not in policy:
        if policy and "shoot_options" in policy:
            raise ValueError("INVALID_SETTING:delivery_selector_version")
        return 1
    from .domain.settings import validate_decision_policy
    validate_decision_policy(policy)
    return policy["delivery_selector_version"]


def shoot_options(policy):
    return policy["shoot_options"] if delivery_selector_version(policy) in (2, 3, 4) else None


def delivery_enabled(settings):
    policy = getattr(settings, "decision_policy", None)
    if delivery_selector_version(policy) in (2, 3, 4):
        if getattr(settings, "workflow_version", 2) != 3:
            raise ValueError("INVALID_SETTING:shoot_workflow")
        return shoot_options(policy)["enabled"]
    options = delivery_options(policy)
    return bool(getattr(settings, "workflow_version", 2) == 3 and options and options["enabled"])


# v11.19 T4: revision 3 = revision 2 for every source mode (JPG + RAW, RAW only, two folders).
# Revisions 1 and 2 stay RAW-only, so runs analysed with them keep their results.
RAW_QUALITY_VERSION = 3


def _raw_quality_profile(settings):
    profile = settings.decision_policy or {}
    return (settings.workflow_version == 3
            and profile.get("id") == FACTORY and profile.get("mode") == "less_review"
            and delivery_selector_version(profile) == 4)


def enable_raw_quality_revision(settings):
    """Freeze the quality revision only at the new-analysis entry point."""
    if not _raw_quality_profile(settings):
        return settings
    return replace(settings, decision_policy=dict(settings.decision_policy, raw_quality_version=RAW_QUALITY_VERSION))


def raw_quality_revision_enabled(settings):
    version = (settings.decision_policy or {}).get("raw_quality_version")
    if not _raw_quality_profile(settings) or type(version) is not int:
        return False
    return version == RAW_QUALITY_VERSION or (version in (1, 2) and settings.source_mode == "RAW_ONLY")


def raw_quality_nearby(settings):
    """Revision 2 behaviour (nearby groups, table surface, confirmed motion); revision 3 keeps it."""
    return raw_quality_revision_enabled(settings) and settings.decision_policy["raw_quality_version"] in (2, 3)


def factory_snapshot(mode="automatic", *, policy_version=1, variant_policy_version=0,
                     less_review_policy_version=None, v9_recipe_version=0, compact_shoot_cap=2,
                     include_delivery=True):
    compact_cap({"compact_shoot_cap": compact_shoot_cap})
    recipe = policy_version if less_review_policy_version is None else less_review_policy_version
    if (mode not in ALL_MODES or policy_version not in (0, 1)
            or (mode == "standard" and policy_version == 0)
            or type(variant_policy_version) is not int or variant_policy_version not in (0, 1)
            or variant_policy_version > policy_version
            or type(recipe) is not int or recipe not in (0, 1) or recipe > policy_version
            or type(v9_recipe_version) is not int or v9_recipe_version not in (0, 1)
            or v9_recipe_version > policy_version or (v9_recipe_version and variant_policy_version)):
        raise ValueError("Chế độ lọc không hợp lệ.")
    new_less = mode == "less_review" and recipe == 1
    rules = {}
    for key in RULES:
        if key == "EVIDENCE_UNKNOWN" and (policy_version == 0 or mode != "cautious"):
            continue
        action = "keep"
        if key in {"CONFIRMED_DUPLICATE", "SAME_MOMENT"}:
            action = "reject"
        elif key == "FACE_CHECK_UNAVAILABLE":
            action = "technical"
        elif new_less:
            action = "reject" if key in {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE", "EDGE_INTRUDER"} else "keep"
        elif key in {"SIMILAR_REVIEW", "TURNED_AWAY"}:
            action = "review"
        elif mode == "cautious":
            action = "review"
        elif mode == "less_review" and key in LEGACY_REJECTABLE | {"FACE_NOT_VISIBLE", "FACE_REGION_UNCERTAIN", "AWAY_FROM_CAMERA"}:
            action = "review"
        elif mode in {"automatic", "standard"} and key in {"EYES_CLOSED", "BLUR", "MOTION_BLUR", "DARK_IMAGE"}:
            action = "reject"
        if policy_version == 1 and mode in {"standard", "automatic"} and key == "EDGE_INTRUDER":
            action = "reject"
        # An abstention alone does not ask the photographer to change delivery.
        rules[key] = {"enabled": True, "action": action, "fallback": "keep"}
    params = dict(PARAMS)
    if policy_version == 0:
        params.pop("edge_reject_min_area")
    if variant_policy_version == 1:
        params["burst_gap_s"] = 3.0
    quota = {"standard": "hard", "cautious": "none"}.get(mode, "soft") if policy_version == 1 else "soft"
    result = {"id": FACTORY, "version": 1, "policy_version": policy_version,
            "less_review_policy_version": recipe, "quota_strategy": "none" if new_less else quota,
            "name": "OTIS mặc định", "mode": mode, "params": params, "rules": rules}
    if variant_policy_version == 1:
        result["variant_policy_version"] = variant_policy_version
    if v9_recipe_version:
        result["v9_recipe_version"] = v9_recipe_version
    if compact_shoot_cap != 2:
        result["compact_shoot_cap"] = compact_shoot_cap
    if include_delivery and new_less and not variant_policy_version:
        from .domain.settings import DELIVERY_DEFAULTS
        result.update(delivery_context_version=1, delivery_options=dict(DELIVERY_DEFAULTS))
    return result


def factory_delivery_only(old, new):
    """The default profile permits only its dedicated Phase 2 options to change."""
    if delivery_selector_version(old) in (2, 3, 4) or delivery_selector_version(new) in (2, 3, 4):
        if delivery_selector_version(old) != delivery_selector_version(new):
            return False
        editable = {"delivery_options", "shoot_options", "keep_budget"}
        unchanged = {k: v for k, v in old.items() if k not in editable} == {
            k: v for k, v in new.items() if k not in editable}
        return unchanged and {
            k: v for k, v in old["delivery_options"].items() if k != "enabled"
        } == {k: v for k, v in new["delivery_options"].items() if k != "enabled"}
    return (delivery_options(old) is not None and new.get("delivery_context_version") == 1
            and isinstance(new.get("delivery_options"), dict)
            and {k:v for k,v in old.items() if k != "delivery_options"}
                == {k:v for k,v in new.items() if k != "delivery_options"})


def rule_actions(code, policy_version):
    allowed = ["keep", "review"]
    if (code in LEGACY_REJECTABLE or code in {"CONFIRMED_DUPLICATE", "SAME_MOMENT"}
            or (code == "EDGE_INTRUDER" and policy_version == 1)):
        allowed.append("reject")
    if code == "FACE_CHECK_UNAVAILABLE":
        allowed.append("technical")
    return allowed


def snapshot_settings(settings, snapshot):
    from .domain.settings import validate_decision_policy

    validate_decision_policy(snapshot)
    if delivery_selector_version(snapshot) in (2, 3, 4) and getattr(settings, "workflow_version", 2) != 3:
        raise ValueError("INVALID_SETTING:shoot_workflow")
    mapped = {k: v for k, v in snapshot["params"].items() if k in PARAMS and hasattr(settings, k)}
    return replace(settings, **mapped, decision_policy=deepcopy(snapshot))


MIGRATION_IGNORED = frozenset({"dark_warning_enabled"})


class ProfileStore:
    """Store only user overrides, allowing each mode to supply its own defaults."""

    def __init__(self, db, previous, *, migrate_v7_default=True, ui_less_review_default=False,
                 enable_shoot_v2=False, enable_shoot_v3=False, enable_shoot_v4=False):
        self.db = db
        # R2 activation is an explicit current-selection opt-in. Passive/history
        # consumers and older callers keep V1 until the selector integration gate.
        self.enable_shoot_v2 = enable_shoot_v2
        self.enable_shoot_v3 = enable_shoot_v3
        self.enable_shoot_v4 = enable_shoot_v4
        with atomic_write(db):
            db.execute("CREATE TABLE IF NOT EXISTS decision_profiles "
                       "(id TEXT PRIMARY KEY, name TEXT COLLATE NOCASE UNIQUE, version INTEGER, payload TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS decision_profile_default "
                       "(slot INTEGER PRIMARY KEY CHECK(slot=1), profile TEXT, mode TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS personal_filter_switch "
                       "(slot INTEGER PRIMARY KEY CHECK(slot=1), enabled INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS ui_migrations (name TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS factory_delivery_options "
                       "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS factory_shoot_options "
                       "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            if not db.execute("SELECT 1 FROM decision_profile_default").fetchone():
                migration = factory_snapshot()
                changed = {k: getattr(previous, k) for k, v in PARAMS.items()
                           if hasattr(previous, k) and k not in MIGRATION_IGNORED and getattr(previous, k) != v}
                identifier = FACTORY
                if changed:
                    migration["params"].update(changed)
                    identifier = self.save(migration, "Cấu hình đang dùng của tôi", copy=True)
                self.set_default(identifier, migration["mode"])
            marker = "otis_v7_default_automatic_v1"
            if migrate_v7_default and not ui_less_review_default and not db.execute(
                "SELECT 1 FROM ui_migrations WHERE name=?", (marker,)
            ).fetchone():
                db.execute("UPDATE decision_profile_default SET mode='automatic' "
                           "WHERE slot=1 AND profile=? AND mode='less_review'", (FACTORY,))
                db.execute("INSERT INTO ui_migrations(name) VALUES(?)", (marker,))
            # UI-only, one-time default selection; no profile payload or saved policy changes.
            marker = "otis_v9_ui_default_less_review_v1"
            if ui_less_review_default and not db.execute(
                "SELECT 1 FROM ui_migrations WHERE name=?", (marker,)
            ).fetchone():
                db.execute("UPDATE decision_profile_default SET mode='less_review' "
                           "WHERE slot=1 AND profile=? AND mode='automatic'", (FACTORY,))
                db.execute("INSERT INTO ui_migrations(name) VALUES(?)", (marker,))

    def personal_enabled(self):
        row = self.db.execute("SELECT enabled FROM personal_filter_switch WHERE slot=1").fetchone()
        return bool(row and row[0])

    def set_personal_enabled(self, enabled):
        with atomic_write(self.db):
            self.db.execute("INSERT OR REPLACE INTO personal_filter_switch VALUES (1,?)", (int(enabled),))

    def choices(self):
        return [(FACTORY, "OTIS mặc định"), *[(r[0], r[1]) for r in self.db.execute(
            "SELECT id,name FROM decision_profiles ORDER BY name COLLATE NOCASE")]]

    def default(self):
        return tuple(self.db.execute("SELECT profile,mode FROM decision_profile_default WHERE slot=1").fetchone())

    def set_default(self, identifier, mode):
        with atomic_write(self.db):
            self.snapshot(identifier, mode)
            self.db.execute("INSERT OR REPLACE INTO decision_profile_default VALUES(1,?,?)", (identifier, mode))

    def snapshot(self, identifier, mode, *, selector_version=None):
        if identifier == FACTORY and mode == "cautious" and self.enable_shoot_v4 and selector_version in (None, 4):
            # v11.19 T2: Thận trọng = the Ít duyệt pipeline + a review-biased final step.
            snapshot = self.snapshot(FACTORY, "less_review", selector_version=4)
            if snapshot.get("delivery_selector_version") == 4:
                snapshot["cautious_review_version"] = CAUTIOUS_REVIEW_VERSION
                return snapshot
        snapshot = factory_snapshot(mode)
        requested = (4 if self.enable_shoot_v4 else 3 if self.enable_shoot_v3 else 2 if self.enable_shoot_v2 else 1) if selector_version is None else selector_version
        if type(requested) is not int or requested not in (1, 2, 3, 4):
            raise ValueError("INVALID_SETTING:delivery_selector_version")
        if identifier == FACTORY:
            if delivery_options(snapshot) is not None:
                row = self.db.execute("SELECT payload FROM factory_delivery_options WHERE slot=1").fetchone()
                if row is not None:
                    from .domain.settings import validate_delivery_options
                    options = json.loads(row[0])
                    validate_delivery_options(options)
                    snapshot["delivery_options"] = options
                if requested == 2:
                    from .domain.settings import SHOOT_DEFAULTS, validate_shoot_options
                    with atomic_write(self.db):
                        row = self.db.execute("SELECT payload FROM factory_shoot_options WHERE slot=1").fetchone()
                        if row is None:
                            options = dict(SHOOT_DEFAULTS, enabled=snapshot["delivery_options"]["enabled"])
                            self.db.execute("INSERT INTO factory_shoot_options VALUES(1,?)",
                                            (json.dumps(options, sort_keys=True),))
                        else:
                            options = json.loads(row[0])
                            validate_shoot_options(options)
                    snapshot.update(delivery_selector_version=2, shoot_options=options)
                    # Only the frozen snapshot carries the V2 mirror; the V1 row is immutable here.
                    snapshot["delivery_options"]["enabled"] = options["enabled"]
                elif requested == 3:
                    from .domain.settings import SHOOT_DEFAULTS, validate_shoot_options
                    with atomic_write(self.db):
                        self.db.execute("CREATE TABLE IF NOT EXISTS factory_shoot_options_v3 "
                                        "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
                        row = self.db.execute("SELECT payload FROM factory_shoot_options_v3 WHERE slot=1").fetchone()
                        if row is None:
                            old = self.db.execute("SELECT payload FROM factory_shoot_options WHERE slot=1").fetchone()
                            options = json.loads(old[0]) if old else dict(
                                SHOOT_DEFAULTS, enabled=snapshot["delivery_options"]["enabled"])
                            validate_shoot_options(options)
                            self.db.execute("INSERT INTO factory_shoot_options_v3 VALUES(1,?)",
                                            (json.dumps(options, sort_keys=True),))
                        else:
                            options = json.loads(row[0])
                            validate_shoot_options(options)
                    snapshot.update(delivery_selector_version=3, shoot_options=options)
                    snapshot["delivery_options"]["enabled"] = options["enabled"]
                elif requested == 4:
                    from .domain.settings import SHOOT_DEFAULTS, validate_shoot_options
                    with atomic_write(self.db):
                        self.db.execute("CREATE TABLE IF NOT EXISTS factory_shoot_options_v4 "
                                        "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
                        row=self.db.execute("SELECT payload FROM factory_shoot_options_v4 WHERE slot=1").fetchone()
                        if row is None:
                            options=dict(SHOOT_DEFAULTS,duo_cap=1,enabled=snapshot["delivery_options"]["enabled"])
                            # A new versioned option set, never rewriting the old one.
                            old_table=self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='factory_shoot_options_v3'").fetchone()
                            if old_table:
                                old=self.db.execute("SELECT payload FROM factory_shoot_options_v3 WHERE slot=1").fetchone()
                                if old:
                                    prior=json.loads(old[0]);validate_shoot_options(prior)
                                    options["enabled"]=prior["enabled"]
                            validate_shoot_options(options)
                            self.db.execute("INSERT INTO factory_shoot_options_v4 VALUES(1,?)",(json.dumps(options,sort_keys=True),))
                        else:
                            options=json.loads(row[0]);validate_shoot_options(options)
                    snapshot.update(delivery_selector_version=4,shoot_options=options)
                    snapshot["delivery_options"]["enabled"]=options["enabled"]
                    snapshot["keep_budget"]=self._factory_keep_budget()
            return snapshot
        row = self.db.execute("SELECT name,version,payload FROM decision_profiles WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("Gu đã bị xóa. Hãy chọn lại.")
        overrides = json.loads(row[2])
        snapshot = factory_snapshot(mode, policy_version=overrides.get("policy_version", 0),
                                    variant_policy_version=overrides.get("variant_policy_version", 0),
                                    less_review_policy_version=overrides.get("less_review_policy_version", 0),
                                    v9_recipe_version=overrides.get("v9_recipe_version", 0),
                                    compact_shoot_cap=compact_cap(overrides), include_delivery=False)
        snapshot.update(id=identifier, name=row[0], version=row[1])
        snapshot["params"].update(overrides["params"])
        for rule, values in overrides["rules"].items():
            if rule in snapshot["rules"]:
                snapshot["rules"][rule].update(values)
        return snapshot

    def _factory_keep_budget(self):
        """New installations use v9. Older settings migrate only on explicit opt-in."""
        from .domain.settings import KEEP_BUDGET_DEFAULTS_V9, validate_keep_budget_options
        with atomic_write(self.db):
            self.db.execute("CREATE TABLE IF NOT EXISTS factory_keep_budget_v9 "
                            "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            row = self.db.execute("SELECT payload FROM factory_keep_budget_v9 WHERE slot=1").fetchone()
            if row:
                options = json.loads(row[0])
                validate_keep_budget_options(options)
                return options
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                               "AND name GLOB 'factory_keep_budget_v[1-8]'").fetchone():
                return self._legacy_keep_budget()
            options = dict(KEEP_BUDGET_DEFAULTS_V9)
            self.db.execute("INSERT INTO factory_keep_budget_v9 VALUES(1,?)",
                            (json.dumps(options, sort_keys=True),))
            return options

    def _legacy_keep_budget(self):
        """v11.19 T1: factory keep budget v8 in its own table, seeded once from the v7 table (every
        v7 choice kept), else v6, v5, ... v1. The fit options start at their defaults (fit off, PD-F1).
        v11.15/v11.16/v11.17 PD-02 did the same for v5/v6/v7.

        factory_keep_budget_v1..v7 are read only, never rewritten.
        """
        from .domain.settings import KEEP_BUDGET_DEFAULTS_V8, validate_keep_budget_options
        with atomic_write(self.db):
            self.db.execute("CREATE TABLE IF NOT EXISTS factory_keep_budget_v8 "
                            "(slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            row = self.db.execute("SELECT payload FROM factory_keep_budget_v8 WHERE slot=1").fetchone()
            if row is None:
                options = dict(KEEP_BUDGET_DEFAULTS_V8)
                for table in ("factory_keep_budget_v7", "factory_keep_budget_v6", "factory_keep_budget_v5",
                              "factory_keep_budget_v4",
                              "factory_keep_budget_v3", "factory_keep_budget_v2", "factory_keep_budget_v1"):
                    exists = self.db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                             "AND name=?", (table,)).fetchone()
                    old = exists and self.db.execute(f"SELECT payload FROM {table} WHERE slot=1").fetchone()
                    if old:
                        prior = json.loads(old[0])
                        validate_keep_budget_options(prior)
                        keys = ("enabled", "target_max_percent", "target_min_percent")
                        if prior.get("version") in (6, 7):
                            keys += ("pose_cap", "moment_scope", "keep_orientations")
                        if prior.get("version") == 7:
                            keys += ("decor_layout",)
                        options.update({k: prior[k] for k in keys})
                        break
                validate_keep_budget_options(options)
                self.db.execute("INSERT INTO factory_keep_budget_v8 VALUES(1,?)",
                                (json.dumps(options, sort_keys=True),))
            else:
                options = json.loads(row[0])
        validate_keep_budget_options(options)
        return options

    def save_factory_delivery(self, draft, *, expected=None):
        """The only editable fields on the protected factory Less Review profile."""
        from .domain.settings import validate_decision_policy
        validate_decision_policy(draft)
        # v11.19 T2: Thận trọng shares the factory options; its marker is not an editable field.
        draft = {k: v for k, v in draft.items() if k != "cautious_review_version"}
        if expected is not None:
            expected = {k: v for k, v in expected.items() if k != "cautious_review_version"}
        options = delivery_options(draft)
        if options is None:
            raise ValueError("INVALID_SETTING:delivery_scope")
        with atomic_write(self.db):
            version = delivery_selector_version(draft)
            current = self.snapshot(FACTORY, "less_review", selector_version=version)
            if not factory_delivery_only(current, draft) or (expected is not None and current != expected):
                raise ValueError("INVALID_SETTING:factory_delivery_changed")
            if version == 2:
                self.db.execute("INSERT OR REPLACE INTO factory_shoot_options VALUES(1,?)",
                                (json.dumps(shoot_options(draft), sort_keys=True),))
            elif version == 3:
                self.db.execute("INSERT OR REPLACE INTO factory_shoot_options_v3 VALUES(1,?)",
                                (json.dumps(shoot_options(draft), sort_keys=True),))
            elif version == 4:
                self.db.execute("INSERT OR REPLACE INTO factory_shoot_options_v4 VALUES(1,?)",
                                (json.dumps(shoot_options(draft), sort_keys=True),))
                if "keep_budget" in draft:
                    from .domain.settings import validate_keep_budget_options
                    validate_keep_budget_options(draft["keep_budget"])
                    budget_version = draft["keep_budget"].get("version")
                    if budget_version not in (8, 9) or budget_version < current["keep_budget"]["version"]:
                        raise ValueError("INVALID_SETTING:keep_budget_version")
                    self._factory_keep_budget()
                    self.db.execute(f"INSERT OR REPLACE INTO factory_keep_budget_v{budget_version} VALUES(1,?)",
                                    (json.dumps(draft["keep_budget"], sort_keys=True),))
            else:
                self.db.execute("INSERT OR REPLACE INTO factory_delivery_options VALUES(1,?)",
                                (json.dumps(options, sort_keys=True),))
        return FACTORY

    def save(self, draft, name, *, copy=False):
        from .domain.settings import validate_decision_policy

        validate_decision_policy(draft)
        name = name.strip()
        if not name or name.casefold() == "otis mặc định".casefold():
            raise ValueError("Nhập tên riêng cho gu.")
        schema = policy_schema(draft)
        variant_version = draft.get("variant_policy_version", 0)
        recipe = draft.get("less_review_policy_version", 0)
        template = factory_snapshot(draft["mode"], policy_version=schema, variant_policy_version=variant_version,
                                    less_review_policy_version=recipe, include_delivery=False)
        changes = {"policy_version": schema, "less_review_policy_version": recipe,
                   "params": {k: v for k, v in draft["params"].items() if k not in template["params"] or template["params"][k] != v},
                   "rules": {}}
        for key, rule in draft["rules"].items():
            delta = {k: v for k, v in rule.items() if k not in template["rules"].get(key, {}) or v != template["rules"][key][k]}
            if delta:
                changes["rules"][key] = delta
        if variant_version:
            changes["variant_policy_version"] = variant_version
        if draft.get("v9_recipe_version"):
            changes["v9_recipe_version"] = draft["v9_recipe_version"]
        if compact_cap(draft) != 2:
            changes["compact_shoot_cap"] = compact_cap(draft)
        identifier = draft["id"]
        with atomic_write(self.db):
            # Keep overrides matching this mode's defaults if inherited from a different mode.
            if identifier != FACTORY:
                source = self.snapshot(identifier, draft["mode"])
                if source["version"] != draft["version"]:
                    raise ValueError("Gu đã thay đổi. Hãy mở lại.")
                payload = self.db.execute("SELECT payload FROM decision_profiles WHERE id=?", (identifier,)).fetchone()[0]
                for key, values in json.loads(payload)["rules"].items():
                    if key not in draft["rules"]:
                        changes["rules"][key] = values
                        continue
                    for field, value in values.items():
                        if draft["rules"][key].get(field) == value:
                            changes["rules"].setdefault(key, {})[field] = value
            data = json.dumps(changes, ensure_ascii=False)
            if identifier == FACTORY or copy:
                identifier = uuid4().hex
                self.db.execute("INSERT INTO decision_profiles VALUES(?,?,1,?)", (identifier, name, data))
            else:
                self.db.execute("UPDATE decision_profiles SET name=?,version=version+1,payload=? WHERE id=?",
                                (name, data, identifier))
        return identifier

    def delete(self, draft):
        if draft["id"] == FACTORY:
            raise ValueError("Mẫu OTIS mặc định được bảo vệ.")
        with atomic_write(self.db):
            cursor = self.db.execute("DELETE FROM decision_profiles WHERE id=? AND version=?",
                                     (draft["id"], draft["version"]))
            if not cursor.rowcount:
                raise ValueError("Gu đã thay đổi. Hãy mở lại.")
            self.db.execute("UPDATE decision_profile_default SET profile=? WHERE profile=?", (FACTORY, draft["id"]))
