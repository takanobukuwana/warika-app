# app.py — 役職割合割り勘（スマホ対応Webアプリ / Streamlit）
# 仕様：
#  - リーダー配分：部長=30%, 所長=20%, 係長=15%（役職内は人数按分）
#  - 残り35%：原則「一般で均等割」／一般=0なら「参加者全員で均等割」
#  - 1人あたり額の順位制約：部長 ≥ 所長 ≥ 係長 ≥ 一般（PAVAで最小変更補正）
#  - 端数単位（1/10/100）と丸め方法（round/ceil/floor）を選択可
#  - 最後に最大剰余法で合計（単位丸め後の目標）に一致

import math
import unicodedata
from collections import defaultdict
import streamlit as st

# ---- ページ設定（スマホで見やすく） ----
st.set_page_config(page_title="役職割合割り勘", layout="centered")  # layout="wide"でも可

ROLES = ["部長", "所長", "係長", "一般"]
ROLE_ORDER = {"部長": 0, "所長": 1, "係長": 2, "一般": 3}  # 小さいほど上位
LEADER_PCT = {"部長": 30.0, "所長": 20.0, "係長": 15.0}     # 合計65%
GENERAL_PCT = 35.0

def normalize_text(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip()

def round_to_unit(x: float, unit: int, method: str) -> int:
    if unit <= 0:
        raise ValueError("unit must be positive")
    if method == "round":
        return int(math.floor((x + unit / 2) / unit) * unit)  # 四捨五入（half-up）
    elif method == "ceil":
        return int(math.ceil(x / unit) * unit)
    elif method == "floor":
        return int(math.floor(x / unit) * unit)
    else:
        raise ValueError("unknown rounding method")

def yen(n: float | int) -> str:
    return f"{int(round(n)):,} 円"

def isotonic_desc(values_by_role: dict[str, float], counts: dict[str, int]) -> dict[str, float]:
    """降順（部長≥所長≥係長≥一般）の重み付き単調回帰（PAVA）。"""
    present = [r for r in ROLES if counts.get(r, 0) > 0 and r in values_by_role]
    if len(present) <= 1:
        return {r: values_by_role[r] for r in present}
    # 部長→所長→係長→一般 の順でブロック
    blocks = []
    for r in present:
        blocks.append({"roles": [r], "w": float(counts[r]), "avg": float(values_by_role[r])})
    i = 0
    while i < len(blocks) - 1:
        if blocks[i]["avg"] < blocks[i+1]["avg"] - 1e-12:
            w = blocks[i]["w"] + blocks[i+1]["w"]
            avg = (blocks[i]["avg"]*blocks[i]["w"] + blocks[i+1]["avg"]*blocks[i+1]["w"]) / w
            roles = blocks[i]["roles"] + blocks[i+1]["roles"]
            blocks[i:i+2] = [{"roles": roles, "w": w, "avg": avg}]
            i = max(i-1, 0)
        else:
            i += 1
    adjusted = {}
    for b in blocks:
        for r in b["roles"]:
            adjusted[r] = b["avg"]
    return adjusted

def build_slots(total_input: float, counts: dict[str, int], unit: int, method: str):
    """1人あたり額を算出→順位制約補正→個々スロットに展開。"""
    notes = []
    total_people = sum(counts.values())
    if total_people <= 0:
        return [], 0, ["参加人数が 0 名です。"]

    target_collect = round_to_unit(total_input, unit, method)
    leader_pool_raw = total_input * (sum(LEADER_PCT.values()) / 100.0)  # 65%
    general_pool_raw = total_input * (GENERAL_PCT / 100.0)              # 35%

    general_count = counts.get("一般", 0)
    leader_present = [r for r in LEADER_PCT if counts.get(r, 0) > 0]
    leader_count_total = sum(counts.get(r, 0) for r in leader_present)

    scale = (target_collect / total_input) if total_input > 0 else 0.0
    leader_pool = leader_pool_raw * scale
    general_pool = general_pool_raw * scale

    values_per = {}  # 役職ごとの 1人あたり理論値
    if leader_count_total > 0 and general_count > 0:
        sum_pct_present = sum(LEADER_PCT[r] for r in leader_present)
        for r in leader_present:
            role_target = leader_pool * (LEADER_PCT[r] / sum_pct_present)
            values_per[r] = role_target / counts[r]
        values_per["一般"] = general_pool / general_count
    elif leader_count_total > 0 and general_count == 0:
        sum_pct_present = sum(LEADER_PCT[r] for r in leader_present)
        base_per = {}
        for r in leader_present:
            role_target = leader_pool * (LEADER_PCT[r] / sum_pct_present)
            base_per[r] = role_target / counts[r]
        equal_extra = general_pool / leader_count_total if leader_count_total > 0 else 0.0
        for r in leader_present:
            values_per[r] = base_per[r] + equal_extra
        notes.append("一般=0名: 残り35%は参加者全員で均等割しました。")
    elif leader_count_total == 0 and general_count > 0:
        values_per["一般"] = general_pool / general_count
        target_collect = round_to_unit(general_pool_raw, unit, method)
        notes.append("部長/所長/係長=0名: 35%（一般分）のみ回収します。")
    else:
        return [], 0, ["リーダー層と一般がともに 0 名です。"]

    per_adjusted = isotonic_desc(values_per, counts)  # 順位制約を適用

    # スロット化（丸めはここで。総額の微調整は最大剰余法）
    slots = []
    for r in ROLES:
        c = counts.get(r, 0)
        if c <= 0 or r not in per_adjusted:
            continue
        per_exact = per_adjusted[r]
        per_rounded = round_to_unit(per_exact, unit, method)
        for _ in range(c):
            slots.append({"role": r, "exact": per_exact, "rounded": per_rounded})
    return slots, target_collect, notes

def apply_largest_remainder(slots: list[dict], target_collect: int, unit: int):
    """最大剰余法：不足は上位優先、取り過ぎは下位優先で配分し、順位を崩しにくく。"""
    if not slots:
        return slots, 0
    current = sum(s["rounded"] for s in slots)
    diff = target_collect - current
    if diff == 0 or unit <= 0:
        return slots, current

    step = unit if diff > 0 else -unit
    need = abs(diff) // unit
    for s in slots:
        s["residual"] = s["exact"] - s["rounded"]

    if diff > 0:
        # 加算：residual大 & 上位役職優先
        idxs = sorted(
            range(len(slots)),
            key=lambda i: (slots[i]["residual"], -ROLE_ORDER.get(slots[i]["role"], 99)),
            reverse=True
        )
    else:
        # 減算：residual小 & 下位役職優先
        idxs = sorted(
            range(len(slots)),
            key=lambda i: (slots[i]["residual"], ROLE_ORDER.get(slots[i]["role"], 99)),
            reverse=False
        )

    i = 0
    applied = 0
    while applied < need and idxs:
        j = idxs[i % len(idxs)]
        if step < 0 and slots[j]["rounded"] + step < 0:
            i += 1
            if i > len(idxs) * 2:
                break
            continue
        slots[j]["rounded"] += step
        applied += 1
        i += 1
    return slots, sum(s["rounded"] for s in slots)

# ----------------- Streamlit UI -----------------
st.title("💴 役職割合割り勘（スマホ対応）")

with st.form("inputs"):
    col1, col2 = st.columns(2)
    with col1:
        unit = st.selectbox("端数単位", options=[1, 10, 100], index=1, help="1/10/100円単位で丸め")
        method = st.selectbox("丸め方法", options=["round", "ceil", "floor"], index=0,
                              help="round=四捨五入 / ceil=切り上げ / floor=切り捨て")
    with col2:
        total_input = st.number_input("合計金額（円）", min_value=0, step=1000, value=12000)

    st.markdown("### 人数（0可）")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        n_b = st.number_input("部長", min_value=0, step=1, value=1)
    with c2:
        n_s = st.number_input("所長", min_value=0, step=1, value=1)
    with c3:
        n_k = st.number_input("係長", min_value=0, step=1, value=2)
    with c4:
        n_g = st.number_input("一般", min_value=0, step=1, value=0)

    submitted = st.form_submit_button("計算する")

if submitted:
    counts = {"部長": n_b, "所長": n_s, "係長": n_k, "一般": n_g}
    slots, target_collect, notes = build_slots(total_input, counts, unit, method)
    slots, collected = apply_largest_remainder(slots, target_collect, unit)

    if notes:
        for n in notes:
            st.info(n)

    # 集計表示
    role_amounts = defaultdict(lambda: defaultdict(int))
    role_subtotals = defaultdict(int)
    role_people = defaultdict(int)
    for s in slots:
        role_amounts[s["role"]][s["rounded"]] += 1
        role_subtotals[s["role"]] += s["rounded"]
        role_people[s["role"]] += 1

    st.subheader("結果")
    cA, cB, cC = st.columns(3)
    cA.metric("目標回収額", yen(target_collect))
    cB.metric("回収合計", yen(collected))
    cC.metric("差額", yen(collected - target_collect))

    for r in ROLES:
        c = role_people.get(r, 0)
        if c == 0:
            continue
        st.markdown(f"**{r}（{c}名）**")
        pairs = sorted(role_amounts[r].items(), key=lambda kv: kv[0], reverse=True)
        dist = " / ".join([f"{yen(k)} × {v}名" for k, v in pairs]) if pairs else "(0)"
        subtotal = role_subtotals[r]
        per_avg = subtotal / c if c else 0
        st.write(f"- 内訳: {dist}")
        st.write(f"- 小計: {yen(subtotal)} / 平均/人: {yen(per_avg)}")

    st.divider()
    st.caption("順位制約（部長 ≥ 所長 ≥ 係長 ≥ 一般）を満たすよう最小変更で補正。端数調整は最大剰余法。")