# FightIQ Database Schema

> Source of truth for all tables in the FightIQ modeling pipeline.
> See `Decisions/003 — Modeling System Architecture.md` in the vault for context.

---

## Leakage Safety Legend

Each field is marked:

- ✅ **safe** — raw historical fact, safe for training as long as `event_date < target_fight_date`
- ⚠ **derived** — computed from safe fields with strict prior-fight filter
- ❌ **unsafe** — includes future data relative to target fight; display only
- — **meta** — not a feature, metadata only

---

## Existing Tables (already loaded)

### `fighters`
| Column | Type | Source | Safety |
|---|---|---|---|
| id | SERIAL PK | — | meta |
| url | TEXT UNIQUE | UFCStats | meta |
| first_name | TEXT | UFCStats | meta |
| last_name | TEXT | UFCStats | meta |
| nickname | TEXT | UFCStats | meta |
| height_cm | NUMERIC | UFCStats (parsed) | ✅ safe |
| weight_lbs | INTEGER | UFCStats (parsed) | ✅ safe |
| reach_cm | NUMERIC | UFCStats (parsed) | ✅ safe |
| stance | TEXT | UFCStats | ✅ safe |
| dob | DATE | UFCStats | ✅ safe (compute age at target_date) |

### `events`
| Column | Type | Source | Safety |
|---|---|---|---|
| id | SERIAL PK | — | meta |
| url | TEXT UNIQUE | UFCStats | meta |
| name | TEXT | UFCStats | meta |
| event_date | DATE | UFCStats | ✅ safe |
| location | TEXT | UFCStats | ✅ safe |

### `fights`
| Column | Type | Source | Safety |
|---|---|---|---|
| id | SERIAL PK | — | meta |
| url | TEXT UNIQUE | UFCStats | meta |
| event_id | INT FK → events.id | UFCStats | meta |
| fighter_1_id | INT FK → fighters.id | UFCStats | meta |
| fighter_2_id | INT FK → fighters.id | UFCStats | meta |
| winner_id | INT FK → fighters.id | UFCStats | 🎯 training label |
| weightclass | TEXT | UFCStats | ✅ safe |
| is_title_fight | BOOLEAN | derived | ✅ safe |
| method | TEXT | UFCStats | ✅ safe |
| method_detail | TEXT | UFCStats | ✅ safe |
| round | INTEGER | UFCStats | ✅ safe |
| time | TEXT (mm:ss) | UFCStats | ✅ safe |
| time_format | TEXT | UFCStats | ✅ safe |
| referee | TEXT | UFCStats | ✅ safe |

### `fight_stats`
One row per fighter per round. 40,272 rows. Atomic source for all stat aggregation.

| Column | Type | Safety |
|---|---|---|
| id, fight_id, fighter_id, round | — | meta |
| knockdowns, sig_str_landed, sig_str_attempted | INTEGER | ✅ safe |
| total_str_landed, total_str_attempted | INTEGER | ✅ safe |
| td_landed, td_attempted | INTEGER | ✅ safe |
| sub_attempts, reversals, ctrl_time_sec | INTEGER | ✅ safe |
| head_landed / body_landed / leg_landed | INTEGER | ✅ safe |
| distance_landed / clinch_landed / ground_landed | INTEGER | ✅ safe |
| (and corresponding _attempted columns) | INTEGER | ✅ safe |

---

## New Tables

---

### `fighter_fight_totals`

**Purpose:** Atomic unit for feature building. One row per fighter per fight (two rows per fight total). Each row contains that fighter's own stats + the stats their opponent landed on them.

**Source:** `fight_stats` (summed across rounds) + `fights` + `events`.

**Leakage safety:** All fields are raw historical facts. Safe for training *when filtered with `event_date < target_fight_date`*.

| Column | Type | Source | Safety | Notes |
|---|---|---|---|---|
| id | SERIAL PK | — | meta | |
| fight_id | INT FK → fights.id | fights | meta | |
| fighter_id | INT FK → fighters.id | fights | meta | |
| opponent_id | INT FK → fighters.id | fights | meta | |
| event_id | INT FK → events.id | fights | meta | |
| event_date | DATE | events (denormalized) | ✅ safe | denormalized for query speed — critical for the `< target_date` filter |
| is_winner | BOOLEAN | fights.winner_id | ✅ safe | `winner_id = fighter_id` |
| method | TEXT | fights | ✅ safe | |
| rounds_completed | INTEGER | fights.round | ✅ safe | |
| fight_duration_sec | INTEGER | derived from round + time | ✅ safe | `(round-1)*300 + parse_time_sec(time)` |
| weightclass | TEXT | fights (cleaned) | ✅ safe | " Bout" suffix stripped |
| is_title_fight | BOOLEAN | fights | ✅ safe | |
| **Own stats (summed across rounds)** | | | | |
| sig_str_landed | INT | fight_stats SUM | ✅ safe | |
| sig_str_attempted | INT | fight_stats SUM | ✅ safe | |
| total_str_landed | INT | fight_stats SUM | ✅ safe | |
| total_str_attempted | INT | fight_stats SUM | ✅ safe | |
| td_landed | INT | fight_stats SUM | ✅ safe | |
| td_attempted | INT | fight_stats SUM | ✅ safe | |
| ctrl_time_sec | INT | fight_stats SUM | ✅ safe | |
| sub_attempts | INT | fight_stats SUM | ✅ safe | |
| knockdowns | INT | fight_stats SUM | ✅ safe | |
| reversals | INT | fight_stats SUM | ✅ safe | |
| head_landed / head_attempted | INT | fight_stats SUM | ✅ safe | |
| body_landed / body_attempted | INT | fight_stats SUM | ✅ safe | |
| leg_landed / leg_attempted | INT | fight_stats SUM | ✅ safe | |
| distance_landed / distance_attempted | INT | fight_stats SUM | ✅ safe | |
| clinch_landed / clinch_attempted | INT | fight_stats SUM | ✅ safe | |
| ground_landed / ground_attempted | INT | fight_stats SUM | ✅ safe | |
| **Absorbed stats (opponent's own stats against this fighter)** | | | | |
| sig_str_absorbed | INT | opponent row | ✅ safe | defense proxy |
| sig_str_absorbed_attempted | INT | opponent row | ✅ safe | opponent output denominator |
| td_absorbed | INT | opponent row | ✅ safe | |
| td_absorbed_attempted | INT | opponent row | ✅ safe | for takedown defense |
| ctrl_time_absorbed_sec | INT | opponent row | ✅ safe | time spent being controlled |
| knockdowns_absorbed | INT | opponent row | ✅ safe | |
| sub_attempts_absorbed | INT | opponent row | ✅ safe | |

**Indexes:**
- `(fighter_id, event_date DESC)` — primary query pattern for pre-fight history lookup
- `(fight_id)` — join key
- `UNIQUE (fight_id, fighter_id)` — prevents double-inserts

---

### `prefight_matchup_snapshots`

**Purpose:** For every historical fight, both fighters' feature vectors as they were *before* that fight. This is the table the model trains on.

**Source:** `fighter_fight_totals` filtered by `event_date < snapshot.event_date`.

**Leakage safety:** All features are ⚠ **derived** but built with strict prior-fight filter enforced in code. Label (`winner_id`) is the training target.

For v1 we store features as JSONB to allow feature-list iteration without schema migrations. Once the feature set stabilizes we can flatten to columns.

| Column | Type | Safety | Notes |
|---|---|---|---|
| id | SERIAL PK | meta | |
| fight_id | INT FK → fights.id UNIQUE | meta | |
| event_date | DATE | meta | denormalized |
| fighter_a_id | INT FK → fighters.id | meta | `fighter_1_id` from fights |
| fighter_b_id | INT FK → fighters.id | meta | `fighter_2_id` from fights |
| winner_id | INT FK → fighters.id | 🎯 label | training target |
| weightclass | TEXT | ✅ safe | |
| is_title_fight | BOOLEAN | ✅ safe | |
| a_features | JSONB | ⚠ derived | career + last-5 features for fighter A |
| b_features | JSONB | ⚠ derived | career + last-5 features for fighter B |
| diff_features | JSONB | ⚠ derived | A - B for every numeric key |
| interaction_features | JSONB | ⚠ derived | matchup crosses (a_offense vs b_defense) |
| generated_at | TIMESTAMP | meta | for pipeline debugging |

**Feature list (v1 — career and last-5 variants):**

Per fighter, for each horizon (`career`, `last5`):

| Feature key | Definition |
|---|---|
| `fights` | count of prior UFC fights |
| `sig_str_pm` | sig strikes landed per minute of fight time |
| `sig_str_acc` | sig strikes landed / attempted |
| `sig_str_absorbed_pm` | opponent sig strikes landed against this fighter per minute |
| `sig_str_def` | 1 - (absorbed / opponent_attempted) — striking defense |
| `td_pm` | takedowns landed per 15 min |
| `td_acc` | td landed / attempted |
| `td_def` | 1 - (td_absorbed / td_absorbed_attempted) |
| `ctrl_min_pf` | control minutes per fight |
| `ctrl_allowed_pf` | ctrl minutes against, per fight |
| `sub_att_pf` | sub attempts per fight |
| `kd_pf` | knockdowns per fight |
| `finish_rate` | wins by KO/Sub / total fights |
| `win_rate` | wins / total fights |

**Interaction features (v1):**

| Feature key | Definition |
|---|---|
| `a_strike_off_vs_b_strike_def` | a.career.sig_str_pm − b.career.sig_str_absorbed_pm |
| `a_td_off_vs_b_td_def` | a.career.td_pm − (1 − b.career.td_def) |
| `a_ctrl_vs_b_ctrl_allowed` | a.career.ctrl_min_pf − b.career.ctrl_allowed_pf |
| `a_sub_att_vs_b_sub_allowed` | a.career.sub_att_pf − b.career.sub_attempts_absorbed_pf |

Mirror for fighter B on each. Future phases add style-tag clash indicators and common-opponent features.

**Indexes:**
- `UNIQUE (fight_id)` — one snapshot per historical fight
- `(event_date)` — for chronological train/test splits

---

### `fighter_profiles`

**Purpose:** Cached "current view" of each fighter for the frontend. What `fighter.py` and `lookup.py` return.

**Leakage safety:** ❌ **unsafe for training by design.** Computed on all known fights up to present. Display only.

| Column | Type | Safety | Notes |
|---|---|---|---|
| fighter_id | INT PK FK → fighters.id | meta | |
| name | TEXT | meta | denormalized |
| stance | TEXT | — | |
| weight_lbs | INT | — | |
| reach_cm | NUMERIC | — | |
| ufc_fights | INT | ❌ unsafe | |
| sig_str_per_min | FLOAT | ❌ unsafe | |
| sig_str_accuracy | FLOAT | ❌ unsafe | |
| td_per_min | FLOAT | ❌ unsafe | |
| td_accuracy | FLOAT | ❌ unsafe | |
| ctrl_min_per_fight | FLOAT | ❌ unsafe | |
| sub_attempts | FLOAT | ❌ unsafe | per fight |
| finish_rate | FLOAT | ❌ unsafe | |
| striking_volume_pctl | INT | ❌ unsafe | 0-100 rank |
| striking_accuracy_pctl | INT | ❌ unsafe | |
| grappling_pctl | INT | ❌ unsafe | |
| control_pctl | INT | ❌ unsafe | |
| submission_pctl | INT | ❌ unsafe | |
| finish_rate_pctl | INT | ❌ unsafe | |
| last_outcome | TEXT | ❌ unsafe | |
| last_method | TEXT | ❌ unsafe | |
| last_fight_date | DATE | — | |
| low_confidence | BOOLEAN | — | < 5 UFC fights |
| computed_at | TIMESTAMP | meta | |

---

### `odds_snapshots`

**Purpose:** Historical odds per fight per book. Enables fair-probability computation and edge detection.

**Source:** The Odds API + manual closing line imports. Not yet implemented — schema defined for future phase.

| Column | Type | Safety | Notes |
|---|---|---|---|
| id | SERIAL PK | meta | |
| fight_id | INT FK → fights.id | meta | |
| fighter_a_id | INT FK → fighters.id | meta | |
| fighter_b_id | INT FK → fighters.id | meta | |
| book | TEXT | ✅ safe | e.g. "draftkings", "pinnacle" |
| market_type | TEXT | ✅ safe | "moneyline", "method", "rounds" |
| fighter_a_odds | INT | ✅ safe | American odds |
| fighter_b_odds | INT | ✅ safe | American odds |
| fighter_a_implied | FLOAT | ⚠ derived | 1/decimal_odds |
| fighter_b_implied | FLOAT | ⚠ derived | |
| fighter_a_fair | FLOAT | ⚠ derived | vig-removed |
| fighter_b_fair | FLOAT | ⚠ derived | |
| overround | FLOAT | ⚠ derived | total implied − 1 |
| snapshot_ts | TIMESTAMPTZ | ✅ safe | when odds were captured |
| is_closing | BOOLEAN | ✅ safe | closing line flag |

**Indexes:**
- `(fight_id, book, market_type, snapshot_ts)` — time series lookup
- `(fight_id, is_closing) WHERE is_closing = TRUE` — fast closing line queries

---

### `model_outputs`

**Purpose:** Model predictions per fight. Enables backtesting, calibration tracking, and explanation attribution.

**Source:** Model inference pipeline. Not yet implemented — schema defined.

| Column | Type | Safety | Notes |
|---|---|---|---|
| id | SERIAL PK | meta | |
| fight_id | INT FK → fights.id | meta | |
| fighter_a_id | INT FK → fighters.id | meta | |
| fighter_b_id | INT FK → fighters.id | meta | |
| model_version | TEXT | meta | e.g. "logreg_v1" |
| p_fighter_a | FLOAT | ⚠ derived | predicted win probability |
| p_fighter_b | FLOAT | ⚠ derived | `1 - p_fighter_a` |
| confidence | FLOAT | ⚠ derived | distance from 0.5, or model-specific |
| feature_attribution | JSONB | ⚠ derived | top-k feature contributions for explanation |
| predicted_at | TIMESTAMPTZ | meta | |

**Indexes:**
- `(fight_id, model_version)` — unique per fight per model version
- `(predicted_at DESC)` — time series tracking

---

## Foreign Key Graph

```
events (768)
  └── fights (8,625)
        ├── fighter_fight_totals (target: ~17,250)
        ├── prefight_matchup_snapshots (target: ~8,625)
        ├── odds_snapshots (future)
        └── model_outputs (future)

fighters (4,482)
  ├── fight_stats (40,272)
  ├── fighter_fight_totals (~17,250)
  └── fighter_profiles (2,647 with ≥1 UFC fight)
```

---

## What This Schema Enforces

1. **Single source of truth for training data.** `prefight_matchup_snapshots` is the only table the model reads from. If a feature isn't in there, the model can't use it.
2. **Leakage safety is a property of the table, not the query.** `fighter_fight_totals` has no pre-computed aggregates — every feature is computed at snapshot time with `event_date < target`.
3. **Display and training are separated.** `fighter_profiles` is unsafe by design and clearly labeled. Anyone tempted to train on it must first rename the table.
4. **Feature set is iterable without migrations.** JSONB on snapshots means adding features is code-only until the schema stabilizes.
