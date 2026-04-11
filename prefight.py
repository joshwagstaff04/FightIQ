"""
Leakage-safe pre-fight feature generator.

Given a target fight (or target fighter + date), computes feature vectors
using ONLY fights that occurred strictly before the target date.

Enforcement:  event_date < target_date   (not <=)

This is the single source of features for model training.
See docs/schema.md and Decisions/003 for architecture context.
"""

import os
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()


# ---------------------------------------------------------------------------
# Horizon definitions — Decision 003 locks v1 to career + last-5 only
# ---------------------------------------------------------------------------

HORIZONS = {
    "career": None,  # all prior fights
    "last5":  5,     # most recent 5 prior fights
}


# ---------------------------------------------------------------------------
# Core lookup: get a fighter's prior fights before a target date
# ---------------------------------------------------------------------------

def get_prior_fights(cur, fighter_id: int, target_date, limit=None):
    """
    Return fighter_fight_totals rows for this fighter where event_date < target_date.
    Ordered most-recent-first. Enforces the leakage-safety rule.
    """
    q = """
        SELECT *
        FROM fighter_fight_totals
        WHERE fighter_id = %s
          AND event_date < %s
        ORDER BY event_date DESC
    """
    params = [fighter_id, target_date]
    if limit is not None:
        q += " LIMIT %s"
        params.append(limit)
    cur.execute(q, params)
    return cur.fetchall()


# ---------------------------------------------------------------------------
# Feature aggregation from a list of prior-fight rows
# ---------------------------------------------------------------------------

def _safe_div(num, denom):
    """Divide, returning None on zero/None denominator."""
    if denom is None or denom == 0 or num is None:
        return None
    return num / denom


def _is_finish(method: str) -> bool:
    if not method:
        return False
    m = method.lower()
    return "ko" in m or "submission" in m or "tko" in m


def aggregate_features(fights: list) -> dict:
    """
    Collapse a list of fighter_fight_totals rows into one feature dict.
    Returns all None values if there are no fights — caller handles sample size.
    """
    n = len(fights)
    if n == 0:
        return {
            "fights": 0,
            "sig_str_pm":              None,
            "sig_str_acc":             None,
            "sig_str_absorbed_pm":     None,
            "sig_str_def":             None,
            "td_per_15":               None,
            "td_acc":                  None,
            "td_def":                  None,
            "ctrl_min_pf":             None,
            "ctrl_allowed_pf":         None,
            "sub_att_pf":              None,
            "sub_att_absorbed_pf":     None,
            "kd_pf":                   None,
            "kd_absorbed_pf":          None,
            "finish_rate":             None,
            "win_rate":                None,
        }

    # Sums across all prior fights
    total_time_sec = sum(f["fight_duration_sec"] for f in fights)
    total_time_min = total_time_sec / 60.0 if total_time_sec else 0

    sum_sig_landed       = sum(f["sig_str_landed"]           for f in fights)
    sum_sig_attempted    = sum(f["sig_str_attempted"]        for f in fights)
    sum_sig_absorbed     = sum(f["sig_str_absorbed"]         for f in fights)
    sum_sig_abs_attempted= sum(f["sig_str_absorbed_attempted"] for f in fights)

    sum_td_landed        = sum(f["td_landed"]                for f in fights)
    sum_td_attempted     = sum(f["td_attempted"]             for f in fights)
    sum_td_absorbed      = sum(f["td_absorbed"]              for f in fights)
    sum_td_abs_attempted = sum(f["td_absorbed_attempted"]    for f in fights)

    sum_ctrl_sec         = sum(f["ctrl_time_sec"]            for f in fights)
    sum_ctrl_abs_sec     = sum(f["ctrl_time_absorbed_sec"]   for f in fights)

    sum_sub_att          = sum(f["sub_attempts"]             for f in fights)
    sum_sub_att_abs      = sum(f["sub_attempts_absorbed"]    for f in fights)
    sum_kd               = sum(f["knockdowns"]               for f in fights)
    sum_kd_abs           = sum(f["knockdowns_absorbed"]      for f in fights)

    wins   = sum(1 for f in fights if f["is_winner"])
    finishes_for = sum(1 for f in fights if f["is_winner"] and _is_finish(f["method"]))

    return {
        "fights": n,

        # Striking volume / accuracy
        "sig_str_pm":          _safe_div(sum_sig_landed,    total_time_min),
        "sig_str_acc":         _safe_div(sum_sig_landed,    sum_sig_attempted),
        "sig_str_absorbed_pm": _safe_div(sum_sig_absorbed,  total_time_min),
        "sig_str_def":         _safe_div(
            sum_sig_abs_attempted - sum_sig_absorbed,
            sum_sig_abs_attempted
        ),

        # Grappling volume / accuracy / defense
        "td_per_15":           _safe_div(sum_td_landed * 15.0, total_time_min),
        "td_acc":              _safe_div(sum_td_landed, sum_td_attempted),
        "td_def":              _safe_div(
            sum_td_abs_attempted - sum_td_absorbed,
            sum_td_abs_attempted
        ),

        # Control game
        "ctrl_min_pf":         (sum_ctrl_sec / 60.0) / n,
        "ctrl_allowed_pf":     (sum_ctrl_abs_sec / 60.0) / n,

        # Submission threat / vulnerability
        "sub_att_pf":          sum_sub_att / n,
        "sub_att_absorbed_pf": sum_sub_att_abs / n,

        # Power
        "kd_pf":               sum_kd / n,
        "kd_absorbed_pf":      sum_kd_abs / n,

        # Outcomes
        "finish_rate":         finishes_for / n,
        "win_rate":            wins / n,
    }


# ---------------------------------------------------------------------------
# Build pre-fight features for one fighter at a target date
# ---------------------------------------------------------------------------

def build_fighter_prefight(cur, fighter_id: int, target_date) -> dict:
    """
    Return a flat dict of features prefixed by horizon:
      career_sig_str_pm, career_td_def, last5_sig_str_pm, ...
    """
    out = {}
    for horizon_name, limit in HORIZONS.items():
        prior = get_prior_fights(cur, fighter_id, target_date, limit=limit)
        feats = aggregate_features(prior)
        for k, v in feats.items():
            out[f"{horizon_name}_{k}"] = v
    return out


# ---------------------------------------------------------------------------
# Build a full pre-fight matchup snapshot for one historical fight
# ---------------------------------------------------------------------------

def build_snapshot(cur, fight_id: int) -> dict:
    """
    Return the full snapshot dict for a historical fight:
      - metadata (fight_id, event_date, fighter_a_id, fighter_b_id, winner_id, ...)
      - a_features
      - b_features
      - diff_features  (a - b for every numeric key)
      - interaction_features
    """
    cur.execute("""
        SELECT
            f.id              AS fight_id,
            f.fighter_1_id    AS fighter_a_id,
            f.fighter_2_id    AS fighter_b_id,
            f.winner_id,
            TRIM(REGEXP_REPLACE(f.weightclass, 'Bout$', '')) AS weightclass,
            f.is_title_fight,
            e.event_date
        FROM fights f
        JOIN events e ON e.id = f.event_id
        WHERE f.id = %s
    """, (fight_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"fight_id {fight_id} not found")

    target_date = row["event_date"]
    fighter_a_id = row["fighter_a_id"]
    fighter_b_id = row["fighter_b_id"]

    # Leakage-safe: event_date < target_date (strict)
    a_feats = build_fighter_prefight(cur, fighter_a_id, target_date)
    b_feats = build_fighter_prefight(cur, fighter_b_id, target_date)

    # Differentials: a - b for every numeric key
    diff = {}
    for key in a_feats:
        a_val, b_val = a_feats[key], b_feats[key]
        if a_val is not None and b_val is not None:
            diff[key] = a_val - b_val
        else:
            diff[key] = None

    # Interaction features (career horizon only — matchup math)
    interactions = _build_interactions(a_feats, b_feats)

    return {
        "fight_id":       row["fight_id"],
        "event_date":     target_date,
        "fighter_a_id":   fighter_a_id,
        "fighter_b_id":   fighter_b_id,
        "winner_id":      row["winner_id"],
        "weightclass":    row["weightclass"],
        "is_title_fight": row["is_title_fight"],
        "a_features":     a_feats,
        "b_features":     b_feats,
        "diff_features":  diff,
        "interaction_features": interactions,
    }


def _build_interactions(a: dict, b: dict) -> dict:
    """Matchup-cross features: A's offense vs B's defense, etc. Career horizon only."""
    def sub(x, y):
        if x is None or y is None:
            return None
        return x - y

    return {
        # A's offense vs B's defense
        "a_strike_off_vs_b_strike_def": sub(a["career_sig_str_pm"],  b["career_sig_str_absorbed_pm"]),
        "a_td_off_vs_b_td_def":         sub(a["career_td_per_15"],   b["career_td_per_15"] and (1 - b["career_td_def"]) * b["career_td_per_15"] if b["career_td_def"] is not None else None),
        "a_ctrl_vs_b_ctrl_allowed":     sub(a["career_ctrl_min_pf"], b["career_ctrl_allowed_pf"]),
        "a_sub_threat_vs_b_sub_vuln":   sub(a["career_sub_att_pf"],  b["career_sub_att_absorbed_pf"]),
        "a_kd_threat_vs_b_kd_vuln":     sub(a["career_kd_pf"],       b["career_kd_absorbed_pf"]),

        # B's offense vs A's defense
        "b_strike_off_vs_a_strike_def": sub(b["career_sig_str_pm"],  a["career_sig_str_absorbed_pm"]),
        "b_ctrl_vs_a_ctrl_allowed":     sub(b["career_ctrl_min_pf"], a["career_ctrl_allowed_pf"]),
        "b_sub_threat_vs_a_sub_vuln":   sub(b["career_sub_att_pf"],  a["career_sub_att_absorbed_pf"]),
        "b_kd_threat_vs_a_kd_vuln":     sub(b["career_kd_pf"],       a["career_kd_absorbed_pf"]),
    }


# ---------------------------------------------------------------------------
# Pretty printer for manual validation
# ---------------------------------------------------------------------------

def print_snapshot(snapshot: dict, fighter_a_name: str = "A", fighter_b_name: str = "B"):
    """Human-readable dump of a snapshot — for validation only."""
    print(f"\n=== Snapshot: {fighter_a_name} vs {fighter_b_name} ===")
    print(f"fight_id:    {snapshot['fight_id']}")
    print(f"date:        {snapshot['event_date']}")
    print(f"weightclass: {snapshot['weightclass']}")
    winner = snapshot["winner_id"]
    if winner == snapshot["fighter_a_id"]:
        print(f"winner:      {fighter_a_name}")
    elif winner == snapshot["fighter_b_id"]:
        print(f"winner:      {fighter_b_name}")
    else:
        print(f"winner:      — (draw/NC)")

    a, b = snapshot["a_features"], snapshot["b_features"]
    print(f"\n  {'':28} {fighter_a_name[:15]:>15}  {fighter_b_name[:15]:>15}")
    keys = [
        ("career_fights",          "Prior UFC fights"),
        ("career_sig_str_pm",      "Sig strikes/min"),
        ("career_sig_str_acc",     "Sig strike acc"),
        ("career_sig_str_def",     "Sig strike def"),
        ("career_td_per_15",       "TD/15 min"),
        ("career_td_acc",          "TD accuracy"),
        ("career_td_def",          "TD defense"),
        ("career_ctrl_min_pf",     "Ctrl min/fight"),
        ("career_ctrl_allowed_pf", "Ctrl allowed/fight"),
        ("career_sub_att_pf",      "Sub attempts/fight"),
        ("career_kd_pf",           "Knockdowns/fight"),
        ("career_finish_rate",     "Finish rate"),
        ("career_win_rate",        "Win rate"),
    ]
    for k, label in keys:
        av = _fmt(a.get(k))
        bv = _fmt(b.get(k))
        print(f"  {label:28} {av:>15}  {bv:>15}")

    print("\n  --- Last 5 (recent form) ---")
    for k in ["last5_fights", "last5_sig_str_pm", "last5_td_per_15",
              "last5_ctrl_min_pf", "last5_win_rate"]:
        label = k.replace("last5_", "").replace("_", " ")
        print(f"  {label:28} {_fmt(a.get(k)):>15}  {_fmt(b.get(k)):>15}")


def _fmt(v):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)
