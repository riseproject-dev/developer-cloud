# RISC-V Developer Cloud

Welcome to the central repository for the **RISC-V Developer Cloud** management software, hardware bring-up specifications, and CI integration architecture.

## About RISE

[RISE](https://riseproject.dev) is a collaborative, industry-led initiative under the Linux Foundation that accelerates open-source software development for the RISC-V architecture.

---

## 1. Vision & Purpose

The core mission of the **RISC-V Developer Cloud** is to **democratize access to physical RISC-V hardware**, accelerating software maturity, toolchain readiness, kernel enablement, and upstreaming across the entire ecosystem.

* **Moving Beyond QEMU:** Software emulation via QEMU is widely available, but physical silicon is essential for validating real-world hardware performance, cache hierarchies, memory controller behavior, hardware vector extensions (RVV), peripheral driver stability, and true hardware regression testing.
* **Empowering Open-Source Maintainers:** Providing reliable, automated bare-metal infrastructure enables distribution maintainers (Debian, Ubuntu, RHEL, Gentoo) and upstream developers to build, test, and benchmark daily mainline kernels and application toolchains directly on real RISC-V hardware.

---

## 2. Current Rollout Status

* **Hosting Partners:** **Oregon State University Open Source Lab (OSU-OSL)** (North America) and **Scaleway** (Europe).
* **Current Phase:** **Phase 1 (Labgrid Pilot MVP)** with five bench Zhihe A210 boards online in automated CI and Shelf 1 (10 boards) assembly underway at OSU-OSL.
* **Hardware Fleet:** **100 Alibaba Zhihe A210** boards donated by Alibaba (20 initial pilot units plus 80 factory-modified units with auto-power-on straps), with RVA23 platforms such as the SpacemiT K3 planned next.
* **Live Capabilities:**
  * Nightly Yocto (`riscv/meta-riscv`) U-Boot TFTP netboot CI and Android 17 `fastboot udp` flash and boot CI over Labgrid and GitHub Actions.
  * Live board status, Labgrid reservations, and telemetry on the public [Developer Cloud Hub](https://riseproject-dev.github.io/developer-cloud/hub/static/).
  * Hardware-backed GitHub Actions runner pool integration via `riseproject-dev/riscv-runner` (pilot, one board).

---

## 3. Architecture Roadmap & Phased Execution

The rollout is structured into two macro phases:
* **Phase 1 (Labgrid Pilot):** Delivers automated hardware access for kernel testing, CI runners, and SSH debugging using a lightweight Labgrid setup.
* **Phase 2 (OpenStack Cloud Production):** Scales management into a production multi-tenant bare-metal cloud leveraging OpenStack Ironic, Redfish APIs, and OpenBMC controllers.

```text
Phase 1 (MVP)                             Phase 2 (Production Cloud)
+-----------------------------------+     +-----------------------------------------+
| GitHub Actions Workflow           |     | OpenStack Nova / Ironic Bare-Metal Cloud|
|           │                       |     |                    │                    |
|           ▼                       |     |                    ▼                    |
| Labgrid (Coordinator + Exporter)  | ──► | OpenBMC (D-Bus / Redfish on Exporter)   |
|           │                       |     |                    │                    |
|           ▼                       |     |                    ▼                    |
| DUT Serial/Power + U-Boot TFTP    |     | UEFI PXE Netboot + IPA eMMC Flashing    |
+-----------------------------------+     +-----------------------------------------+
```

---

## 4. Navigation & Documentation Map

### 📁 Architectural Specs (`docs/`)
* **[Management Software Proposal](docs/00-overview/management-software-proposal.md):** Overall project scope, phases, roadmap, and use cases.
* **[Labgrid DHCP & TFTP Research](docs/phase-1-labgrid-pilot/labgrid-dhcp-tftp-research.md):** Labgrid 4-role process model, U-Boot TFTP vs PXE boot flows, and network isolation rules.
* **[OpenBMC RISC-V BMC Plan](docs/phase-2-openbmc-production/openbmc-riscv-bmc-plan.md):** Implementation plan for OpenBMC multi-host Redfish controllers on x86 exporter hardware.
* **[TFTP Boot & GHA Flashing Design](docs/architecture-design/tftp-boot-gha-and-flashing-design.md):** GitHub Actions workflows, TFTP boot, and exclusive container pool testing designs.
* **[Build-Centric TFTP Storage & Release Lifecycle](docs/architecture-design/build-centric-tftp-and-release-lifecycle.md):** Immutable per-build TFTP directory layout, Hetzner cross-compilation CI pipeline, 90-day retention policy, and monthly eMMC release cycle.

### 🔐 Access & Governance (`access/`)
* **[SSH Access Registry](access/README.md):** Git-managed public SSH keys for global maintainers, site-scoped delegations, site service accounts, and audited timed-SSH guest grants.

### 🔌 Hardware Profiles & Specs (`boards/`)
* **[Hardware Catalog & Matrix](boards/README.md):** Target hardware catalog matrix across platforms in the RISC-V Developer Cloud.
* **[Hardware Onboarding Policy](boards/compliance-requirements.md):** Target hardware onboarding tracks, Stage 1-3 compliance gates, RISE source mirroring, binary blob governance, and upstreaming requirements.
* **[Alibaba Zhihe A210](boards/zhihe-a210/README.md):** Hardware overview, source code mirrors, Labgrid CI assets, and [compliance checklist](boards/zhihe-a210/compliance-checklist.md).
