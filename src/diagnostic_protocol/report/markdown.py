"""
report/markdown.py
------------------
Generate a per-theta Markdown diagnostic report summarising Step0, Step1, Step2.

Sections per theta:
  ## Condition: <theta>
  ### Step0: Reproducible Mode Differences
  ### Step1: Layer Support Analysis
  ### Step2: Candidate Mechanism Set
  ### Warnings
"""

from __future__ import annotations

from typing import Dict, List, Optional


def _theta_header(theta) -> str:
    return (
        f"op={theta.op}, bs={theta.bs_kb}KB, batch={theta.batch}, "
        f"uthr={theta.uthr}, sqp={theta.sqp}"
    )


def _fmt_pct(pct: str) -> str:
    return f"p{pct.replace('.', '')}" if "." in pct else f"p{pct}"


def _fmt_pair(ma: str, mb: str) -> str:
    return f"`{ma}` vs `{mb}`"


def build_step0_section(
    u0: set,
    repro_stats: dict,
    structure_result: dict,
    attention_result: dict,
    theta_attention_label: str,
    tau_meta: Optional[dict] = None,
    tau_policy_used: str = "fixed",
    tau_rep: Optional[float] = None,
) -> str:
    lines = ["### Step0: Reproducible Mode Differences", ""]

    # ── Extract all structure_result values up-front ─────────────────────────────────────────
    label = structure_result.get("label", "—")
    best_set = structure_result.get("best_set", structure_result.get("M_plus", []))
    phi = structure_result.get("phi", 0.0)
    delta_phi = structure_result.get("delta_phi", 0.0)
    c_cross = structure_result.get("c_cross", 0.0)
    c_within = structure_result.get("c_within", 0.0)
    coh_z = structure_result.get("coh_z", 0.0)
    polarity = structure_result.get("polarity", "—")
    P_val = structure_result.get("polarity_P", 0.0)
    tau_phi_val = structure_result.get("tau_phi", 0.0)
    tau_dphi_val = structure_result.get("tau_delta_phi", 0.0)
    tau_src = structure_result.get("tau_phi_source", "—")
    null_B = structure_result.get("null_B_used", 0)
    phi1_best = structure_result.get("phi1_best", 0.0)
    phi2_best = structure_result.get("phi2_best", 0.0)
    delta_phi_size = structure_result.get("delta_phi_size", 0.0)
    size2_tie_flag = structure_result.get("size2_tie_flag", False)

    # ── Verdict: Mode structure (label + M+/polarity only) ───────────────────────────────
    lines.append(f"**Mode structure**: `{label}`")
    lines.append(f"- M+: {best_set}  \u2192  `{polarity}`  (P(M+) = {P_val:.3f})")
    lines.append("")

    # ── Verdict: Attention label + per-pair table ────────────────────────────────────
    lines.append(f"**Attention label**: `{theta_attention_label}`")
    if attention_result:
        lines.append("")
        lines.append("| Pair | Label | Admitted pcts |")
        lines.append("|------|-------|---------------|")
        for pair, info in sorted(attention_result.items()):
            ma, mb = pair
            admitted = ", ".join(_fmt_pct(p) for p in info.get("admitted_pcts", []))
            lines.append(f"| {_fmt_pair(ma, mb)} | `{info['label']}` | {admitted} |")
    lines.append("")

    # ── Reproducibility detail ────────────────────────────────────────────────────────────────
    lines.append(f"**U0 size**: {len(u0)} admitted (mode-pair, percentile) triples")
    lines.append("")

    admitted_pairs: Dict = {}
    for (ma, mb, pct) in sorted(u0):
        admitted_pairs.setdefault((ma, mb), []).append(pct)

    if admitted_pairs:
        tau_rep_str = f" = {tau_rep:.2f}" if tau_rep is not None else ""
        lines.append(f"<details><summary>Admitted pairs with \u03c1_rep ranges</summary>")
        lines.append("")
        lines.append("| Pair | Admitted percentiles | \u03c1_rep range |")
        lines.append("|------|---------------------|-------------|")
        for (ma, mb), pcts in sorted(admitted_pairs.items()):
            pair_stats = repro_stats.get((ma, mb), {})
            rho_vals = [pair_stats[p]["rho_rep"] for p in pcts if p in pair_stats]
            rho_str = (
                f"{min(rho_vals):.2f}\u2013{max(rho_vals):.2f}" if rho_vals else "\u2014"
            )
            pcts_str = ", ".join(_fmt_pct(p) for p in sorted(pcts))
            lines.append(f"| {_fmt_pair(ma, mb)} | {pcts_str} | {rho_str} |")
        lines.append("")
        lines.append(f"_\u03c1_rep: reproducibility fraction (conforming runs / total) · Admitted percentiles: those with \u03c1_rep \u2265 \u03c4_rep (\u03c4_rep{tau_rep_str}) · Range: min\u2013max across admitted percentiles_")
        lines.append("")
        lines.append("</details>")
        lines.append("")
    else:
        lines.append("_No reproducible pairs admitted._")
        lines.append("")

    # ── Mode structure statistics (collapsed) ────────────────────────────────────────────
    tie_note = "  ⚠ symmetric complementary-pair tie" if size2_tie_flag else ""
    lines.append("<details><summary>Mode structure statistics (Φ, τ_Φ, size decomposition)</summary>")
    lines.append("")
    lines.append(f"- Φ_max = {phi:.4f}  |  ΔΦ (global) = {delta_phi:.4f}")
    lines.append(f"- C_cross = {c_cross:.4f}  |  C_within = {c_within:.4f}  |  Coh_Z = {coh_z:.4f}")
    lines.append(
        f"- τ_Φ = {tau_phi_val:.4f}  |  τ_ΔΦ = {tau_dphi_val:.4f}"
        f"  (source: {tau_src}, B={null_B})"
    )
    lines.append(
        f"- Φ₁* (size-1 best) = {phi1_best:.4f}  |  Φ₂* (size-2 best) = {phi2_best:.4f}"
        f"  |  ΔΦ_size = {delta_phi_size:+.4f}{tie_note}"
    )
    lines.append("")
    lines.append("</details>")
    lines.append("")

    # ── τ_p^{eff} metadata (collapsed) ──────────────────────────────────────────────────
    if tau_meta:
        lines.append(_build_tau_meta_section(tau_meta, tau_policy_used))

    return "\n".join(lines)


def _build_tau_meta_section(tau_meta: dict, tau_policy_used: str) -> str:
    """Render a collapsible τ_p^{eff} metadata table for one theta."""
    lines = [
        f"<details><summary>\u03c4_p^{{eff}} estimation details ({tau_policy_used} policy only)</summary>",
        "",
        "| pct | τ_base | b_p (uncertainty) | τ_res | τ_eff | source | n_runs | low_conf |",
        "|-----|--------|-------------------|-------|-------|--------|--------|----------|",
    ]
    for pct in sorted(tau_meta, key=lambda x: float(x)):
        m = tau_meta[pct]
        lines.append(
            f"| p{pct} "
            f"| {m['tau_base']:.2f} "
            f"| {m['tau_uncertainty']:.2f} "
            f"| {m['tau_res']:.2f} "
            f"| {m['tau_eff']:.2f} "
            f"| {m['tau_source']} "
            f"| {m['n_runs']} "
            f"| {'⚠️ yes' if m['low_confidence_flag'] else 'no'} |"
        )
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def build_step1_section(
    validity_result: dict,
    layer_support: dict,
    support_structure: dict,
    association_quality: Optional[dict] = None,
) -> str:
    lines = ["### Step1: Layer Support Analysis", ""]

    K     = validity_result.get("K", 0.0)
    rho_bar = validity_result.get("rho_bar1off", 0.0)
    K_on  = validity_result.get("K_on")
    new_pairs = validity_result.get("new_pairs", [])

    # ── Validity check (label first, numeric detail as sub-bullets) ──────────────
    if validity_result.get("is_invalid_on"):
        validity_label = "trace-on non-preservation"
    elif validity_result.get("is_invalid_off"):
        validity_label = "off-run invalid"
    else:
        validity_label = "pass"
    k_thr      = validity_result.get("k_threshold")
    rho_bar_on = validity_result.get("rho_bar1on")
    if validity_label == "pass":
        lines.append("**Validity check**: `pass`")
    else:
        lines.append(f"**Validity check**: failed — `{validity_label}`")
    # K^(1,off) — trace-off preservation inconsistency
    if k_thr is not None:
        cmp_off = "≤" if K <= k_thr else ">"
        flag_off = "✓" if K <= k_thr else "✗"
        lines.append(f"- Trace-off preservation: K^(1,off) = {K:.3f} {cmp_off} {k_thr:.3f}  {flag_off}")
    else:
        lines.append(f"- Trace-off preservation: K^(1,off) = {K:.3f}")
    # K^(1,on) — trace-on preservation inconsistency
    if K_on is not None:
        if k_thr is not None:
            cmp_on  = "≤" if K_on <= k_thr else ">"
            flag_on = "✓" if K_on <= k_thr else "✗"
            lines.append(f"- Trace-on preservation: K^(1,on)  = {K_on:.3f} {cmp_on} {k_thr:.3f}  {flag_on}")
        else:
            lines.append(f"- Trace-on preservation: K^(1,on)  = {K_on:.3f}")
    if new_pairs:
        pass  # new_pairs logged in warnings below; not shown in validity check
    lines.append("")

    # ── Layer structure (label first, G_a scores + gap as sub-bullets) ─────
    struct_label = support_structure.get("label", "—")
    dominant     = support_structure.get("dominant_layer", None)
    gap          = support_structure.get("gap", 0.0)
    top          = support_structure.get("top_layers", [])
    tau_dG_thr   = support_structure.get("tau_delta_G", 0.2)
    tau_G_thr    = support_structure.get("tau_G", 0.5)
    if dominant and "layer-leaning" in struct_label:
        lines.append(f"**Layer structure**: `{struct_label}` (leaning: `{dominant}`)")
    else:
        lines.append(f"**Layer structure**: `{struct_label}`")
    if dominant and "layer-leaning" not in struct_label:
        lines.append(f"- Dominant layer: `{dominant}`")
    cmp_gap  = "≥" if gap >= tau_dG_thr else "<"
    flag_gap = "✓" if gap >= tau_dG_thr else "✗"
    lines.append(f"- Gap (rank1 − rank2): {gap:.4f} {cmp_gap} {tau_dG_thr:.3f} (τ_ΔG)  {flag_gap}")
    if top:
        max_len = max(len(layer) for layer, _ in top)
        lines.append("- G_a scores:")
        for layer, g_c in top:
            bar = "█" * int(round(g_c * 10))
            pad = " " * (max_len - len(layer))
            if g_c > 0.0:
                cmp_g  = "≥" if g_c >= tau_G_thr else "<"
                flag_g = "✓" if g_c >= tau_G_thr else "✗"
                lines.append(f"  - `{layer}`{pad} = {g_c:.4f}  {bar}  {cmp_g} τ_G ({tau_G_thr:.3f}) {flag_g}")
            else:
                lines.append(f"  - `{layer}`{pad} = {g_c:.4f}  {bar}")
    lines.append("")

    # ── Warnings (layer-structure interpretation) ─────────────────────────
    # support_warns explain the layer-structure label (e.g. "No layer exceeded
    # τ_G"); show them before the event linkage quality details so the label →
    # reasoning flow is contiguous.
    _verdict_kw = ("preservation check failed", "labeled Invalid", "labeled invalid")
    validity_warns = [
        w for w in validity_result.get("warnings", [])
        if not any(kw in w for kw in _verdict_kw)
    ]
    support_warns = [
        w for w in support_structure.get("warnings", [])
        if not w.startswith("Marked Invalid")
    ]
    for w in support_warns:
        lines.append(f"> ℹ️ {w}")
    if support_warns:
        lines.append("")

    # ── Event linkage quality (collapsible, like τ_p^{eff}) ────────────────
    if association_quality is not None:
        n_scanned = association_quality.get("n_dirs_scanned", 0)
        lines.append(
            f"<details><summary>Event linkage quality"
            f" (association-quality annotation) — {n_scanned} trace dirs</summary>"
        )
        lines.append("")
        lines.append("| Layer | Dirs w/ data | Mean unmatched rate | Max unmatched rate | Total Dropped | Dirs w/ Dropped>0 |")
        lines.append("|-------|-------------|--------------------|--------------------|---------------|-------------------|")
        for layer in ("uring", "block", "nvme"):
            ld = association_quality.get("layers", {}).get(layer, {})
            n_dirs     = ld.get("n_dirs", 0)
            mean_u     = ld.get("mean_unmatched")
            max_u      = ld.get("max_unmatched")
            total_drop = ld.get("total_dropped", 0)
            n_drop     = ld.get("n_dropped_dirs", 0)
            mean_str   = f"{mean_u:.4%}" if mean_u is not None else "—"
            max_str    = f"{max_u:.4%}"  if max_u  is not None else "—"
            drop_warn  = " ⚠️" if total_drop > 0 else ""
            lines.append(
                f"| `{layer}` | {n_dirs} | {mean_str} | {max_str} "
                f"| {total_drop}{drop_warn} | {n_drop} |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    # validity_warns: trace-run notes (new pairs detected, etc.)
    for w in validity_warns:
        # New-pairs-detected messages are informational: pairs appearing in
        # step1-off outside the Step-0 admission scope are expected and
        # correctly excluded by the protocol ("not adopted").
        icon = "ℹ️" if ("pairs detected" in w and "not adopted" in w) else "⚠️"
        lines.append(f"> {icon} {w}")
    if validity_warns:
        lines.append("")
    lines.append("")
    return "\n".join(lines)


def build_step2_section(
    scope_result: dict,
    focus_tags: List[str],
    search_layers: List[str],
    candidates: List[dict],
    focus_warnings: List[str],
    search_layer_warnings: List[str],
    # Source labels from Step 0/1 — shown in Filtering basis to make the
    # derivation chain explicit (label → derived value).
    mode_structure_label: Optional[str] = None,
    polarity: Optional[str] = None,
    step0_m_plus: Optional[List[str]] = None,   # Step-0 M+ before scope orientation
    attention_label: Optional[str] = None,
    layer_structure_label: Optional[str] = None,
) -> str:
    lines = ["### Step2: Candidate Mechanism Set", ""]

    families = scope_result.get("families", [])
    target = scope_result.get("target_modes", [])

    # ── Admissible candidates table (conclusion before rationale) ────────────
    # Omitted columns:
    #   M_c+ / Focus Tags — constant across all candidates; in Filtering basis.
    #   Layers — per-candidate layer evidence; visible via evidence tags in
    #     "Full candidate explanations".  Removing it keeps the table compact.
    #   Evd — count alone adds little; detail is in "Full candidate explanations".
    if candidates:
        lines.append(f"**Admissible candidates** ({len(candidates)} total):")
        lines.append("")
        lines.append("| # | Class | Family | Handle | Explanation (brief) |")
        lines.append("|---|-------|--------|--------|---------------------|")
        for i, c in enumerate(candidates, 1):
            # Split on ". " (period-space) to avoid cutting on decimal points
            # such as "Table C.2" — split(".") would incorrectly cut there.
            # Strip trailing period for consistent style in table cells.
            exp_brief  = c["explanation"].split(". ")[0].rstrip(".")
            cls        = c.get("candidate_class", "primary")
            cls_badge  = {"primary": "✦", "cross_family_aux": "◇ aux", "workload_aux": "◈ wl"}.\
                         get(cls, cls)
            lines.append(
                f"| {i} | {cls_badge} | `{c['family']}` "
                f"| `{c['handle']}` | {exp_brief} |"
            )
        lines.append("")
        lines.append(
            "_Class: ✦ primary mechanism · ◇ aux cross-family auxiliary probe"
            " · ◈ wl workload auxiliary probe_"
        )
        lines.append("")
    else:
        lines.append("_No candidates generated. Check scope/focus/search-layer inputs._")
        lines.append("")

    # ── Filtering basis (non-collapsed; sub-itemized by stage) ───────────────
    # Stage 1 — Scope: Step-0 mode structure → target modes + retained families.
    # Stage 2/3 — Handle prioritization inputs: Step-0 focus + Step-1 layers.
    # Warnings about search-layer or focus scope follow the Layer-support line
    # where they are contextually relevant (e.g. "all layers used as search
    # layers because Step1 was invalid/unresolved").
    target_fmt   = ", ".join(f"`{m}`" for m in target)   if target       else "—"
    families_fmt = ", ".join(f"`{f}`" for f in families) if families     else "—"
    focus_fmt    = ", ".join(f"`{f}`" for f in focus_tags)   if focus_tags   else "—"
    layers_fmt   = ", ".join(f"`{l}`" for l in search_layers) if search_layers else "—"

    lines.append("**Filtering basis**")
    lines.append(f"- **Scope** (Step\u00a00 \u2192 scope constraint)")
    # Show source labels + Step-0 M+ so the scope-orientation derivation is
    # explicit.  For fast-dominant polarity, M_c+ is the slower complement of
    # Step-0 M+ (paper §Step 2: scope orientation); annotate to avoid confusion.
    if mode_structure_label or polarity or step0_m_plus:
        src_parts = []
        if mode_structure_label:
            src_parts.append(f"mode structure `{mode_structure_label}`")
        if polarity:
            src_parts.append(f"polarity `{polarity}`")
        if step0_m_plus:
            m0_str = ", ".join(f"`{m}`" for m in step0_m_plus)
            src_parts.append(f"M+ {m0_str}")
        is_fast = polarity and "fast" in polarity.lower()
        scope_note = " (slower complement of Step\u2060-0 M+)" if is_fast else ""
        _sep = " \u00b7 "
        lines.append(f"  - Step\u2060-0 output: {_sep.join(src_parts)}")
        lines.append(f"  - Target modes (M_c+): {target_fmt}{scope_note}")
    else:
        lines.append(f"  - Target modes (M_c+): {target_fmt}")
    lines.append(f"  - Mechanism families in scope: {families_fmt}")
    lines.append(f"- **Handle prioritization** (Step\u00a00, Step\u00a01 \u2192 handle selection)")
    # attention label  →  focus tags
    if attention_label:
        lines.append(f"  - Focus (Step\u00a00 \u2192 attention label `{attention_label}`): {focus_fmt}")
    else:
        lines.append(f"  - Focus (Step\u00a00 \u2192 latency regime): {focus_fmt}")
    # Step-1 layer structure label  →  search layers
    if layer_structure_label:
        lines.append(f"  - Layer-support (Step\u00a01 \u2192 `{layer_structure_label}`): {layers_fmt}")
    else:
        lines.append(f"  - Layer-support (Step\u00a01 \u2192 search layers): {layers_fmt}")
    if focus_warnings or search_layer_warnings:
        lines.append("")
        for w in focus_warnings + search_layer_warnings:
            lines.append(f"  > \u2139\ufe0f {w}")
    lines.append("")

    # ── Full candidate explanations (evidence tags + explanation text) ────────
    # Target modes (M_c+) and Reference modes (M_c−) are omitted here:
    # they are constant across all candidates and are already shown in the
    # Filtering basis above.  M_c,act+ (directly actuated subset) is a Step-3
    # concept (SI §Optional target-local response readout) and is shown there.
    if candidates:
        lines.append("<details><summary>Full candidate explanations</summary>")
        lines.append("")
        for i, c in enumerate(candidates, 1):
            evd_tags = c.get("evidence_tags", [])
            cls      = c.get("candidate_class", "primary")
            lines.append(f"**{i}. {c['family']} / {c['handle']}** [{cls}]")
            lines.append("")
            lines.append(c["explanation"])
            lines.append("")
            if evd_tags:
                evd_strs = [f"({t['focus']}, {t['layer']})" for t in evd_tags]
                lines.append(f"- Evidence tags ({len(evd_tags)}): {', '.join(evd_strs)}")
                lines.append("")
        lines.append("</details>")

    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Step 3 report
# ---------------------------------------------------------------------------
_LABEL_ICON = {
    "Supported":          "✅",
    "Partially supported": "🟡",
    "Refuted":            "❌",
    "Inconclusive":       "⬜",
    "Invalid":            "🚫",
}


def build_step3_section(
    candidate_results: List[dict],
    k_threshold: Optional[float] = None,
    tau_delta_R: Optional[float] = None,
    tau_R: Optional[float] = None,
    tau_cov: Optional[float] = None,
) -> str:
    """
    Build the Step-3 Markdown section from a list of per-candidate result dicts
    (as produced by run_diagnostic.run_step3).

    Each result dict has keys:
      candidate, handle, v0, T_c, validity, response_profile, summary, outcome,
      skipped, skip_reason
    """
    lines = ["### Step3: Intervention-Based Verification", ""]

    if not candidate_results:
        lines.append("_No candidates evaluated in Step 3._")
        lines.append("")
        return "\n".join(lines)

    # Overview table (outcome summary — K³/ρ̄ are in per-candidate detail)
    lines.append("**Outcome summary**")
    lines.append("")
    # Focus and Layer are omitted from the summary table:
    #   Focus — constant across all candidates; established in Step 2.
    #   Layer — per-candidate context shown in each candidate's detail section.
    # The summary table focuses on intervention results only.
    lines.append("| # | Handle | Family | v₀ | ΔR_c | R_cov | R_c* | v_c* | Label |")
    lines.append("|---|--------|--------|----|------|-------|------|------|-------|")
    for i, res in enumerate(candidate_results, 1):
        cand = res["candidate"]
        outcome = res.get("outcome", {})
        summ = res.get("summary") or {}
        label = outcome.get("label", "—")
        icon = _LABEL_ICON.get(label, "")
        if res.get("skipped"):
            lines.append(
                f"| {i} | `{res['handle']}` | `{cand.get('family','—')}` "
                f"| {res.get('v0','—')} | — | — | — | — | *skipped* |"
            )
        else:
            dR  = f"{summ.get('delta_R', 0.0):.3f}"
            cov = f"{summ.get('R_cov', 0.0):.2f}"
            rs  = f"{summ.get('R_star', 0.0):.3f}" if summ.get("R_star") is not None else "—"
            vs  = str(outcome.get("v_star", "—"))
            lines.append(
                f"| {i} | `{res['handle']}` | `{cand.get('family','—')}` "
                f"| {res.get('v0','—')} | {dR} | {cov} | {rs} | {vs} "
                f"| {icon} **{label}** |"
            )
    lines.append("")
    lines.append(
        "_\u0394R_c: response span \u00b7 R_cov: reduction coverage"
        " \u00b7 R_c\\*: best reduction \u00b7 v_c\\*: value at best_"
    )
    lines.append("")

    # Per-candidate detail
    for i, res in enumerate(candidate_results, 1):
        cand = res["candidate"]
        handle    = res.get("handle", "—")
        v0        = res.get("v0", "—")
        label     = res.get("outcome", {}).get("label", "—")
        icon      = _LABEL_ICON.get(label, "")
        lines.append(f"#### Candidate {i}: `{cand.get('family','—')}` / `{handle}`")
        lines.append("")

        # Intervention style — shown only for asymmetric interventions, i.e.
        # when the handle directly varies a proper subset of M_c+.
        # (SI §"Optional target-local response readout")
        _local_pre = res.get("local_readout")
        if _local_pre:
            _act = _local_pre.get("actuated_modes", [])
            _tgt = cand.get("target_modes", [])
            if set(_act) != set(_tgt):
                act_fmt = ", ".join(f"`{m}`" for m in _act)
                lines.append("- Intervention style: asymmetric")
                lines.append(f"  - Actuated (M_c,act+): {act_fmt}")
                lines.append("  - Other M_c+ modes: remain at baseline")
        # Validity (label + sub-bullets, mirroring Step1 format).
        # T_c is per-candidate (filtered by M_c+/M_c- and focus tags) and is
        # the admitted basis for both the validity check and the response
        # profile; shown as the last sub-bullet of the validity block.
        validity = res.get("validity") or {}
        Tc = res.get("T_c")
        if validity:
            lines.append("")
            K3      = validity.get("K3", 0.0)
            srw     = validity.get("single_run_warning", False)
            is_inv  = validity.get("is_invalid", False)
            if srw:
                lines.append("**Validity check**: `skipped (single run at v\u2080)`")
            elif is_inv:
                lines.append("**Validity check**: failed \u2014 `baseline ordering not preserved`")
            else:
                lines.append("**Validity check**: `pass`")
            if srw:
                lines.append("- Intervention-side preservation: skipped \u2014 only 1 run at v\u2080")
            elif k_threshold is not None:
                cmp_v  = "\u2264" if K3 <= k_threshold else ">"
                flag_v = "\u2713" if K3 <= k_threshold else "\u2717"
                lines.append(f"- Intervention-side preservation: K\u00b3 = {K3:.3f} {cmp_v} {k_threshold:.3f}  {flag_v}")
            else:
                lines.append(f"- Intervention-side preservation: K\u00b3 = {K3:.3f}")
            if Tc is not None:
                lines.append(f"- Admitted basis: T_c size = {len(Tc)} (pair, pct) entries")
            for w in validity.get("warnings", []):
                lines.append(f"> \u26a0\ufe0f {w}")

        # Skip warning
        if res.get("skipped") and res.get("skip_reason"):
            lines.append("")
            lines.append(f"> ⚠️ Skipped: {res.get('skip_reason')}")

        lines.append("")

        # Response profile table (skip entirely when no profile data)
        profile = res.get("response_profile") or {}
        if not profile:
            continue

        lines.append("**Response profile**:")
        lines.append("")
        # Pre-compute row markers for ΔR_c / R_c* traceability
        _v_star = res.get("outcome", {}).get("v_star")
        _r_by_v = {
            vk: d.get("R")
            for vk, d in profile.items()
            if isinstance(d, dict) and d.get("R") is not None
        }
        _min_v = min(_r_by_v, key=_r_by_v.get) if _r_by_v else None
        lines.append("| Handle value | Δ̄_c^(v) | Δ̄_c^{norm,(v)} | R_c^(v) | \u2265 \u03c4_R | n_pairs |")
        lines.append("|-----------|---------|----------------|---------|-------|---------|")
        for v_key in sorted(profile.keys()):
            d = profile[v_key]
            if isinstance(d, dict):
                db     = f"{d.get('delta_bar', 0.0):.2f}"   if d.get("delta_bar")      is not None else "—"
                dbn    = f"{d.get('delta_bar_norm', 0.0):.4f}" if d.get("delta_bar_norm") is not None else "—"
                R_raw  = d.get("R")
                R      = f"{R_raw:.4f}" if R_raw is not None else "—"
                npairs = d.get("n_pairs", 0)
            else:
                db, dbn, npairs = "—", "—", "—"
                R_raw  = d if isinstance(d, (int, float)) else None
                R      = f"{R_raw:.4f}" if R_raw is not None else "—"
            # Handle value marker: only v₀ (a property of the handle itself)
            marker = " \u2190 v\u2080" if v_key == v0 else ""
            # R_c^(v) suffix: * = R_c* (max), ↓ = ΔR_c min when ≠ v₀
            if R != "—":
                if _v_star is not None and v_key == _v_star:
                    R_cell = R + " *"
                elif _min_v is not None and v_key == _min_v and _min_v != v0:
                    R_cell = R + " \u2193"
                else:
                    R_cell = R
            else:
                R_cell = R
            rcov_flag = "—" if v_key == v0 else (("\u2713" if R_raw >= tau_R else "\u2717") if (tau_R is not None and R_raw is not None) else "—")
            lines.append(f"| {v_key}{marker} | {db} | {dbn} | {R_cell} | {rcov_flag} | {npairs} |")
        lines.append("")
        _tau_R_str = f"{tau_R:.2f}" if tau_R is not None else "?"
        _max_r = max(_r_by_v.values()) if _r_by_v else None
        _min_r = min(_r_by_v.values()) if _r_by_v else None
        lines.append(
            "_\u0394\u0304_c^(v): mean gap (\u03bcs)"
            " \u00b7 \u0394\u0304_c^{norm,(v)}: normalized to v\u2080"
            " \u00b7 R_c^(v): reduction response (>0 = gap narrowed)"
            f" \u00b7 \u2265 \u03c4_R (={_tau_R_str}): R_cov eligibility"
            " \u00b7 n\\_pairs: T_c entries at v_"
        )
        lines.append(
            "_Cell markers in R_c^(v): `*` = R_c\\* (max)"
            " \u00b7 `\u2193` = \u0394R_c min (when \u2260 v\u2080)_"
        )
        lines.append("")

        # Classification block — decision path with threshold checks (mirrors Step1 style)
        summ = res.get("summary") or {}
        if summ and tau_delta_R is not None:
            lines.append(f"**Classification**: {icon} `{label}`")
            delta_R_val = summ.get("delta_R", 0.0)
            R_star_val  = summ.get("R_star")
            R_cov_val   = summ.get("R_cov", 0.0)
            cmp1  = "\u2265" if delta_R_val >= tau_delta_R else "<"
            flag1 = "\u2713" if delta_R_val >= tau_delta_R else "\u2717"
            if _max_r is not None and _min_r is not None:
                _min_fmt = f"({_min_r:.3f})" if _min_r < 0 else f"{_min_r:.3f}"
                _span_note = f" (= {_max_r:.3f} \u2212 {_min_fmt})"
            else:
                _span_note = ""
            lines.append(f"- Active sweep: \u0394R_c = {delta_R_val:.3f}{_span_note} {cmp1} {tau_delta_R:.3f} (\u03c4_\u0394R)  {flag1}")
            if delta_R_val >= tau_delta_R and R_star_val is not None:
                cmp2  = "\u2265" if R_star_val >= tau_R else "<"
                flag2 = "\u2713" if R_star_val >= tau_R else "\u2717"
                lines.append(f"- Meaningful reduction: R_c* = {R_star_val:.3f} {cmp2} {tau_R:.3f} (\u03c4_R)  {flag2}")
                if R_star_val >= tau_R:
                    _n_above = sum(1 for r in _r_by_v.values() if r >= tau_R) if tau_R is not None else None
                    _n_total = len(_r_by_v)
                    _frac_note = f" ({_n_above}/{_n_total})" if _n_above is not None else ""
                    cmp3  = "\u2265" if R_cov_val >= tau_cov else "<"
                    flag3 = "\u2713" if R_cov_val >= tau_cov else "\u2717"
                    lines.append(f"- Broad coverage: R_cov = {R_cov_val:.2f}{_frac_note} {cmp3} {tau_cov:.2f} (\u03c4_cov)  {flag3}")
            lines.append("")

        # Target-local readout — SI appendix only (§ Optional target-local response readout)
        local = res.get("local_readout")
        if local:
            act_modes = ", ".join(local.get("actuated_modes", []))
            lsumm    = local.get("summary") or {}
            lprofile = local.get("response_profile") or {}
            lines.append(
                f"<details><summary>Target-local readout"
                f" (M_c,act⁺ = {{{act_modes}}}) — SI supplementary</summary>"
            )
            lines.append("")
            lines.append(
                "> Auxiliary readout over the directly actuated subpath only."
                " Defined in SI §\"Optional target-local response readout\"."
                " Not used for primary label assignment."
            )
            lines.append("")
            lines.append("| Handle value | R_c,local^(v) |")
            lines.append("|-----------|--------------|")
            for v_key in sorted(lprofile.keys()):
                ld = lprofile[v_key]
                lR = f"{ld.get('R', 0.0):.4f}" if isinstance(ld, dict) else (f"{ld:.4f}" if ld is not None else "—")
                marker = " ←v₀" if v_key == v0 else ""
                lines.append(f"| {v_key}{marker} | {lR} |")
            lines.append("")
            lines.append(
                f"Local: R_cov = {lsumm.get('R_cov', 0.0):.2f} | "
                f"R_c,local* = {lsumm.get('R_star', 0.0):.3f} | "
                f"v_c* = {lsumm.get('v_star', '—')}"
            )
            lines.append("")
            lines.append("</details>")
        lines.append("")

    return "\n".join(lines)


def build_theta_report(
    theta,
    step0_data: dict,
    step1_data: Optional[dict],
    step2_data: Optional[dict],
    step3_data: Optional[dict] = None,
) -> str:
    """
    Build a full Markdown report for one theta condition.

    step0_data: keys u0, repro_stats, structure_result, attention_result, theta_attention_label
    step1_data: keys validity_result, layer_support, support_structure  (or None)
    step2_data: keys scope_result, focus_tags, search_layers, candidates,
                     focus_warnings, search_layer_warnings             (or None)
    step3_data: keys candidate_results                                 (or None)
    """
    all_warnings: List[str] = []

    sections = [f"## Condition: {_theta_header(theta)}", ""]

    # Step0
    s0 = build_step0_section(
        u0=step0_data["u0"],
        repro_stats=step0_data["repro_stats"],
        structure_result=step0_data["structure_result"],
        attention_result=step0_data.get("attention_result", {}),
        theta_attention_label=step0_data.get("theta_attention_label", "None"),
        tau_meta=step0_data.get("tau_meta"),
        tau_policy_used=step0_data.get("tau_policy_used", "fixed"),
        tau_rep=step0_data.get("tau_rep"),
    )
    sections.append(s0)

    if step1_data:
        s1 = build_step1_section(
            validity_result=step1_data["validity_result"],
            layer_support=step1_data["layer_support"],
            support_structure=step1_data["support_structure"],
            association_quality=step1_data.get("association_quality"),
        )
        sections.append(s1)
        all_warnings.extend(step1_data["validity_result"].get("warnings", []))
        all_warnings.extend(step1_data["support_structure"].get("warnings", []))

    if step2_data:
        _sr = step0_data.get("structure_result", {})
        _sl = step1_data["support_structure"].get("label") if step1_data else None
        _m0 = _sr.get("best_set", _sr.get("M_plus", []))
        s2 = build_step2_section(
            scope_result=step2_data["scope_result"],
            focus_tags=step2_data["focus_tags"],
            search_layers=step2_data["search_layers"],
            candidates=step2_data["candidates"],
            focus_warnings=step2_data.get("focus_warnings", []),
            search_layer_warnings=step2_data.get("search_layer_warnings", []),
            mode_structure_label=_sr.get("label"),
            polarity=_sr.get("polarity"),
            step0_m_plus=_m0,
            attention_label=step0_data.get("theta_attention_label"),
            layer_structure_label=_sl,
        )
        sections.append(s2)

    if step3_data:
        s3 = build_step3_section(
            step3_data.get("candidate_results", []),
            k_threshold=step3_data.get("k_threshold"),
            tau_delta_R=step3_data.get("tau_delta_R"),
            tau_R=step3_data.get("tau_R"),
            tau_cov=step3_data.get("tau_cov"),
        )
        sections.append(s3)

    return "\n".join(sections)


def build_full_report(theta_reports: List[str], title: str = "Diagnostic Protocol Report") -> str:
    """
    Assemble a full Markdown report from per-theta sections.
    """
    header = [
        f"# {title}",
        "",
        "> Auto-generated by `run_diagnostic.py`. See `README.md` for methodology notes.",
        "",
        "---",
        "",
    ]
    return "\n".join(header) + "\n\n".join(theta_reports)


def build_step0_summary_md(
    theta_results: List[dict],
    title: str = "Step0 Sweep Summary",
) -> str:
    """
    Build a Markdown table summarising Step0 results for all theta conditions.

    Rows correspond to JSON objects produced by build_theta_json / export_json.
    One theta per row.
    """
    lines = [
        f"# {title} — Step0 Sweep Summary",
        "",
        "> Auto-generated by `run_diagnostic.py`.",
        "",
        "| op | bs (KB) | batch | uthr | sqp | |U0| "
        "| structure | polarity | attention | τ policy | low_conf | step1_eligible |",
        "|-----|---------|-------|------|-----|-------|-----------|----------|-----------|----------|----------|----------------|",
    ]
    for tr in theta_results:
        theta = tr.get("theta", {})
        s0 = tr.get("step0", {})
        structure = s0.get("structure", {})
        tau_meta = s0.get("tau_meta", {})

        any_low_conf = any(
            v.get("low_confidence_flag", False) for v in tau_meta.values()
        ) if tau_meta else False

        u0_size = s0.get("U0_size", 0)
        struct_label = structure.get("label", "—")
        step1_eligible = u0_size > 0 and struct_label != "mixed-weak"

        lines.append(
            f"| {theta.get('op','')} "
            f"| {theta.get('bs_kb','')} "
            f"| {theta.get('batch','')} "
            f"| {theta.get('uthr','')} "
            f"| {theta.get('sqp','')} "
            f"| {u0_size} "
            f"| `{struct_label}` "
            f"| {structure.get('polarity', '—')} "
            f"| `{s0.get('theta_attention_label', '—')}` "
            f"| {s0.get('tau_policy_used', 'fixed')} "
            f"| {'⚠️' if any_low_conf else '–'} "
            f"| {'✓' if step1_eligible else '✕'} |"
        )

    lines.append("")
    return "\n".join(lines)
