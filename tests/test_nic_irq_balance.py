import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "roles/nic_tuning/files/nic-irq-balance"
loader = importlib.machinery.SourceFileLoader("nic_irq_balance", str(SCRIPT))
spec = importlib.util.spec_from_loader("nic_irq_balance", loader)
nib = importlib.util.module_from_spec(spec)
sys.modules["nic_irq_balance"] = nib
loader.exec_module(nib)

INTERRUPTS = """\
            CPU0       CPU1       CPU2       CPU3       CPU4       CPU5       CPU6       CPU7
  24:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1048576-edge      ens1f0-TxRx-0
  25:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1048577-edge      ens1f0-TxRx-1
  26:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1048578-edge      ens1f0-TxRx-2
  27:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1048579-edge      ens1f0-TxRx-3
  28:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1048580-edge      ens1f0-TxRx-4
  30:          0          0          0          0          0          0          0          0  IR-PCI-MSI 1050624-edge      ens1f01-TxRx-0
  40:          0          0          0          0          0          0          0          0  IR-PCI-MSI 3145728-edge      mlx5_comp0@pci:0000:3b:00.0
  41:          0          0          0          0          0          0          0          0  IR-PCI-MSI 3145729-edge      mlx5_comp1@pci:0000:3b:00.0
 NMI:          0          0          0          0          0          0          0          0   Non-maskable interrupts
"""


def make_root(tmp_path: Path, iface: str, numa: str, pci: str | None = None) -> Path:
    dev = tmp_path / "sys/class/net" / iface / "device"
    dev.mkdir(parents=True)
    (dev / "numa_node").write_text(numa + "\n")
    if pci:
        (dev / "uevent").write_text(f"DRIVER=mlx5_core\nPCI_SLOT_NAME={pci}\n")
    for node, cpus in (("0", "0-3"), ("1", "4-7")):
        d = tmp_path / f"sys/devices/system/node/node{node}"
        d.mkdir(parents=True)
        (d / "cpulist").write_text(cpus + "\n")
    (tmp_path / "sys/devices/system/cpu").mkdir(parents=True)
    (tmp_path / "sys/devices/system/cpu/online").write_text("0-7\n")
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/interrupts").write_text(INTERRUPTS)
    for irq in (24, 25, 26, 27, 28, 30, 40, 41):
        (tmp_path / f"proc/irq/{irq}").mkdir(parents=True)
        (tmp_path / f"proc/irq/{irq}/smp_affinity_list").write_text("0-7\n")
    return tmp_path


@pytest.mark.parametrize("text,expected", [
    ("0-3", [0, 1, 2, 3]),
    ("0,2,4-5", [0, 2, 4, 5]),
    ("8-9,1\n", [1, 8, 9]),
    ("", []),
])
def test_parse_cpulist(text, expected):
    assert nib.parse_cpulist(text) == expected


def test_queues_spread_over_local_numa_node(tmp_path):
    root = make_root(tmp_path, "ens1f0", "1")
    plan = nib.build_plan(root, "ens1f0", exclude=set())
    assert plan.numa_node == 1
    assert plan.assignments == {24: 4, 25: 5, 26: 6, 27: 7, 28: 4}


def test_similar_interface_name_is_not_matched(tmp_path):
    root = make_root(tmp_path, "ens1f0", "1")
    plan = nib.build_plan(root, "ens1f0", exclude=set())
    assert 30 not in plan.assignments


def test_excluded_cpus_are_skipped(tmp_path):
    root = make_root(tmp_path, "ens1f0", "0")
    plan = nib.build_plan(root, "ens1f0", exclude={0, 1})
    assert set(plan.assignments.values()) == {2, 3}


def test_mlx5_matched_by_pci_address(tmp_path):
    root = make_root(tmp_path, "ens3f0np0", "0", pci="0000:3b:00.0")
    plan = nib.build_plan(root, "ens3f0np0", exclude=set())
    assert plan.assignments == {40: 0, 41: 1}


def test_unknown_numa_falls_back_to_all_online_cpus(tmp_path):
    root = make_root(tmp_path, "ens1f0", "-1")
    plan = nib.build_plan(root, "ens1f0", exclude=set())
    assert plan.cpus == list(range(8))


def test_apply_writes_affinity(tmp_path):
    root = make_root(tmp_path, "ens1f0", "1")
    assert nib.main(["ens1f0", "--root", str(root)]) == 0
    assert (root / "proc/irq/25/smp_affinity_list").read_text() == "5\n"


def test_dry_run_changes_nothing(tmp_path, capsys):
    root = make_root(tmp_path, "ens1f0", "1")
    nib.main(["ens1f0", "--root", str(root), "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert out["assignments"]["24"] == 4
    assert (root / "proc/irq/24/smp_affinity_list").read_text() == "0-7\n"


def test_all_cpus_excluded_is_an_error(tmp_path):
    root = make_root(tmp_path, "ens1f0", "0")
    with pytest.raises(SystemExit):
        nib.build_plan(root, "ens1f0", exclude={0, 1, 2, 3})
