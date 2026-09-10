from __future__ import annotations

import hashlib
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import pytest

from il18_screen.esm_vhh_design import (
    EsmVhhDesignCampaign,
    EsmVhhHotspotPolicy,
    create_vhh_design_request,
)
from il18_screen.esm_vhh_design_panel import EsmVhhDesignWindow
from il18_screen.esmfold2_remote import EsmFold2ServerProfile
from il18_screen.numbering import NumberingResult


def _numbered_vhh(sequence: str) -> NumberingResult:
    return NumberingResult(
        candidate_id="vhh_scaffold",
        status="numbered",
        scheme="imgt",
        regions={
            "FR1": (1, 26),
            "CDR1": (27, 38),
            "FR2": (39, 55),
            "CDR2": (56, 65),
            "FR3": (66, 104),
            "CDR3": (105, 115),
            "FR4": (116, len(sequence)),
        },
        backend="ANARCII",
        chain_type="H",
    )


def _visible_texts(widget: tk.Misc) -> set[str]:
    texts: set[str] = set()
    for child in widget.winfo_children():
        if isinstance(child, (tk.Label, ttk.Label, ttk.LabelFrame)):
            text = str(child.cget("text")).strip()
            if text:
                texts.add(text)
        texts.update(_visible_texts(child))
    return texts


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk layout contract")
def test_vhh_design_window_uses_concise_copy_and_wrapped_campaign_layout(
    tmp_path: Path,
) -> None:
    root = tk.Tk()
    root.withdraw()
    window = EsmVhhDesignWindow(
        root,
        session=object(),
        profile=EsmFold2ServerProfile(),
        research_root=tmp_path,
    )
    window.withdraw()
    try:
        root.update_idletasks()
        texts = _visible_texts(window)
        assert "靶点位点（可选）" in texts
        assert "例如 L150, Y172；留空则全局设计" not in texts
        assert window.status.get() == "已连接"
        assert int(window.submit_button.grid_info()["row"]) > 0
    finally:
        window.destroy()
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Tk lifecycle contract")
@pytest.mark.parametrize("allow_first_poll", [False, True])
def test_destroyed_vhh_design_window_leaves_no_scheduled_callbacks(
    tmp_path: Path,
    allow_first_poll: bool,
) -> None:
    root = tk.Tk()
    root.withdraw()
    errors: list[str] = []
    root.tk.createcommand("bgerror", errors.append)
    before = set(root.tk.call("after", "info"))
    window = EsmVhhDesignWindow(
        root,
        session=object(),
        profile=EsmFold2ServerProfile(),
        research_root=tmp_path,
    )
    window.withdraw()
    try:
        root.update_idletasks()
        if allow_first_poll:
            root.after(180, root.quit)
            root.mainloop()
        owned_callbacks = set(root.tk.call("after", "info")) - before
        assert owned_callbacks

        window.destroy()
        remaining = owned_callbacks.intersection(root.tk.call("after", "info"))
        root.after(200, root.quit)
        root.mainloop()

        assert remaining == set(), f"closed VHH window still has timers: {remaining}"
        assert errors == [], f"closed VHH window triggered Tcl callbacks: {errors}"
    finally:
        root.destroy()


def test_user_can_prepare_a_cdr3_only_vhh_design_request() -> None:
    scaffold = "A" * 22 + "C" + "A" * 80 + "C" + "A" * 21
    target = "ACDEFGHIKLMNPQRSTVWY" * 5

    request = create_vhh_design_request(
        job_name="steap1_vhh_cdr3_design",
        target_name="steap1_ec_domain",
        target_sequence=target,
        scaffold_name="stable_vhh_framework",
        scaffold_sequence=scaffold,
        numbering=_numbered_vhh(scaffold),
        design_scope="cdr3",
        target_hotspots=("A1", "Y20"),
        campaign=EsmVhhDesignCampaign(
            seed_start=0,
            seed_count=4,
            batch_size=2,
            top_k=6,
            use_scaling_critics=False,
        ),
    )

    prompt = request["binder"]["design_prompt"]
    assert prompt[:104] == scaffold[:104]
    assert prompt[104:115] == "#" * 11
    assert prompt[115:] == scaffold[115:]
    assert request == {
        "schema_version": 1,
        "task_kind": "vhh_binder_design",
        "job_name": "steap1_vhh_cdr3_design",
        "target": {
            "name": "steap1_ec_domain",
            "sequence": target,
            "sequence_sha256": hashlib.sha256(target.encode("ascii")).hexdigest(),
            "hotspots": ["A1", "Y20"],
        },
        "binder": {
            "name": "stable_vhh_framework",
            "scaffold_sequence": scaffold,
            "scaffold_sha256": hashlib.sha256(scaffold.encode("ascii")).hexdigest(),
            "design_prompt": prompt,
            "design_scope": "cdr3",
            "designable_positions": list(range(105, 116)),
            "numbering": {
                "provider": "ANARCII",
                "scheme": "imgt",
                "chain_type": "H",
                "regions": {
                    "CDR1": [27, 38],
                    "CDR2": [56, 65],
                    "CDR3": [105, 115],
                },
            },
        },
        "campaign": {
            "seed_start": 0,
            "seed_count": 4,
            "batch_size": 2,
            "top_k": 6,
            "use_scaling_critics": False,
        },
        "protocol": {
            "name": "biohub-esmfold2-gradient-inversion",
            "optimization_steps": 150,
            "target_chain_count": 1,
            "binder_chain_count": 1,
        },
    }


def test_user_can_prepare_hotspot_gated_v2_request() -> None:
    scaffold = "A" * 22 + "C" + "A" * 80 + "C" + "A" * 21
    target = "ACDEFGHIKLMNPQRSTVWY" * 5

    request = create_vhh_design_request(
        job_name="steap1_vhh_hotspot_gated",
        target_name="steap1_ec_domain",
        target_sequence=target,
        scaffold_name="stable_vhh_framework",
        scaffold_sequence=scaffold,
        numbering=_numbered_vhh(scaffold),
        design_scope="cdr3",
        hotspot_policy=EsmVhhHotspotPolicy(
            core_hotspots=("A1", "A21", "A41"),
            peripheral_hotspots=("C2", "D3", "E4", "F5"),
        ),
        campaign=EsmVhhDesignCampaign(0, 3, 1, 3, False),
    )

    assert request["schema_version"] == 2
    assert request["target"]["hotspots"] == [
        "A1",
        "A21",
        "A41",
        "C2",
        "D3",
        "E4",
        "F5",
    ]
    assert request["target"]["hotspot_policy"] == {
        "core_hotspots": ["A1", "A21", "A41"],
        "peripheral_hotspots": ["C2", "D3", "E4", "F5"],
        "contact_distance_angstrom": 5.0,
        "minimum_core_hits": 1,
        "minimum_total_hits": 3,
        "core_weight": 2.0,
        "peripheral_weight": 1.0,
        "ranking_policy": "weighted_hotspot_coverage_then_iptm",
    }
