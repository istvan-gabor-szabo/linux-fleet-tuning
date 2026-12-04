# linux-fleet-tuning

Ansible roles for the hosts that sit in the hot path: S3 load balancers, storage gateways and proxies. Each role encodes a failure I have seen in production and the fix that stopped it.

| Role | What it does | The failure behind it |
| --- | --- | --- |
| `linux_baseline` | Baseline packages, dpkg holds + unattended-upgrades blacklist, network sysctls, file limits, journald cap, chrony | A nightly unattended upgrade moved one site's load balancers to a HAProxy build with a known bug, and only that site returned 502s |
| `nic_tuning` | Pins each NIC queue's IRQ to a CPU on the NIC's own NUMA node, stops irqbalance, applies ethtool ring/channel sizes at boot | A 100G load balancer dropped tens of thousands of packets per second because every queue's softirq landed on the same few cores |
| `haproxy_s3` | HAProxy in front of S3 gateways: health checks, least-connections, per-client rate limit with 429, Prometheus endpoint, config validated before every reload | One client listing or deleting millions of keys starved every other tenant of the object store |

## Use

```bash
ansible-galaxy collection install -r requirements.yml
ansible-playbook -i inventories/example.ini playbooks/s3-loadbalancers.yml
```

[`playbooks/s3-loadbalancers.yml`](playbooks/s3-loadbalancers.yml) rolls one host at a time (`serial: 1`) and shows the variables that matter. Defaults are in each role's `defaults/main.yml`.

### `nic-irq-balance`

The pinning logic is a small Python tool, usable on its own:

```console
$ nic-irq-balance ens1f0 --exclude-cpus 0-1 --dry-run
{
  "iface": "ens1f0",
  "numa_node": 1,
  "cpus": [24, 25, 26, ...],
  "assignments": {"128": 24, "129": 25, ...}
}
```

It matches queues by interface name (`ixgbe`, `i40e`, `ice`, `bnxt` style) or by PCI address (`mlx5_comp*@pci:...`), falls back to all online CPUs when the NIC reports no NUMA node, and keeps excluded cores free for the application. `--root` points it at a copy of `/proc` and `/sys`, which is how it is tested.

### Rate limiting

`haproxy_s3` tracks requests per source IP in a stick table (10-second window). Above `haproxy_s3_rate_limit` the client gets `429 Too Many Requests` and well-behaved S3 SDKs back off and retry. `haproxy_s3_rate_limit_allowlist` exempts batch hosts that are supposed to be heavy.

## Tests

| Check | How |
| --- | --- |
| IRQ planning logic | `pytest tests/` (12 cases: NUMA placement, exclusions, mlx5 PCI matching, similar interface names, dry run, fallback) |
| Lint | `yamllint .`, `ansible-lint` (production profile), `ruff` |
| Roles end to end | `molecule test`: Ubuntu 24.04 container with systemd, two fake S3 gateways, converge, **idempotence**, then verify |

The Molecule verify step checks that HAProxy's config is valid, both gateways are up, a 60-request burst from one client gets both 200s and 429s, `/metrics` serves HAProxy metrics, HAProxy is held and blacklisted, sysctls are applied, and the IRQ tool places queues on the NIC's NUMA node.

Containers only expose network-namespaced sysctls, and some of those are read-only. `linux_baseline` writes every setting to `/etc/sysctl.d/` but only sets the keys the host lets it write, so the same role works on bare metal, VMs and containers.

On WSL 2, the privileged systemd container clears the host's `binfmt_misc` table, which removes Windows interop. Restore it after a run with `echo ':WSLInterop:M::MZ::/init:PF' | sudo tee /proc/sys/fs/binfmt_misc/register`.

## License

MIT
