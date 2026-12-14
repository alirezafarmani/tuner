#!/usr/bin/env python3
"""
Hardware-Aware Dynamic Linux Server Tuner
Discovers deep hardware metrics and applies adaptive sysctl/limits tuning based on resources.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


class HardwareDiscovery:

    @staticmethod
    def _run_cmd(cmd: list) -> str:
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
            return res.stdout.strip()
        except Exception:
            return ""

    @classmethod
    def get_cpu_info(cls) -> dict:
        info = {
            "vendor": "Unknown",
            "model": "Unknown",
            "arch": "Unknown",
            "cores": os.cpu_count() or 1,
            "threads": os.cpu_count() or 1,
            "freq_mhz": "Unknown",
            "max_freq_mhz": "Unknown"
        }
        
        lscpu_out = cls._run_cmd(["lscpu"])
        for line in lscpu_out.splitlines():
            if ":" in line:
                k, v = [x.strip() for x in line.split(":", 1)]
                if k == "Architecture":
                    info["arch"] = v
                elif k == "Vendor ID":
                    info["vendor"] = v
                elif k == "Model name":
                    info["model"] = v
                elif k == "CPU(s)":
                    info["threads"] = int(v)
                elif k == "Core(s) per socket":
                    info["cores"] = int(v)
                elif k == "CPU MHz":
                    info["freq_mhz"] = v
                elif k == "CPU max MHz":
                    info["max_freq_mhz"] = v

        return info

    @classmethod
    def get_memory_info(cls) -> dict:
        total_kb = 0
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                    break

        total_gb = round(total_kb / (1024 * 1024), 2)

        info = {
            "total_bytes": total_kb * 1024,
            "total_gb": total_gb,
            "brand": "Generic / Hypervisor",
            "speed": "Unknown",
            "form_factor": "Unknown",
            "type": "RAM"
        }

        if os.geteuid() == 0 and shutil.which("dmidecode"):
            dmi_out = cls._run_cmd(["dmidecode", "-t", "memory"])
            speeds = set()
            manufacturers = set()
            form_factors = set()
            types = set()

            for block in dmi_out.split("Memory Device\n"):
                for line in block.splitlines():
                    line = line.strip()
                    if line.startswith("Speed:") and "Unknown" not in line:
                        speeds.add(line.split(":", 1)[1].strip())
                    elif line.startswith("Manufacturer:") and "Unknown" not in line and "NO DIMM" not in line:
                        manufacturers.add(line.split(":", 1)[1].strip())
                    elif line.startswith("Form Factor:") and "Unknown" not in line:
                        form_factors.add(line.split(":", 1)[1].strip())
                    elif line.startswith("Type:") and "Unknown" not in line:
                        types.add(line.split(":", 1)[1].strip())

            if manufacturers:
                info["brand"] = ", ".join(manufacturers)
            if speeds:
                info["speed"] = ", ".join(speeds)
            if form_factors:
                info["form_factor"] = ", ".join(form_factors)
            if types:
                info["type"] = ", ".join(types)

        return info

    @classmethod
    def get_disk_info(cls) -> list:
        disks = []
        lsblk_out = cls._run_cmd(["lsblk", "-J", "-o", "NAME,ROTA,TYPE,SIZE,MOUNTPOINT,FSTYPE"])
        
        if lsblk_out:
            try:
                data = json.loads(lsblk_out)
                devices = data.get("blockdevices", [])
                
                for dev in devices:
                    if dev.get("type") in ["disk", "part"] and dev.get("size"):
                        is_rotational = dev.get("rota") == "1" or dev.get("rota") is True
                        disk_type = "HDD" if is_rotational else "SSD/NVMe"
                        if "nvme" in dev.get("name", ""):
                            disk_type = "NVMe"

                        disks.append({
                            "name": dev.get("name"),
                            "type": disk_type,
                            "size": dev.get("size"),
                            "mountpoint": dev.get("mountpoint") or "None",
                            "fstype": dev.get("fstype") or "raw/extended"
                        })
            except Exception:
                pass
        return disks

    @classmethod
    def collect_all(cls) -> dict:
        return {
            "cpu": cls.get_cpu_info(),
            "memory": cls.get_memory_info(),
            "storage": cls.get_disk_info()
        }


class AdaptiveOptimizer:


    def __init__(self, hw: dict):
        self.hw = hw
        self.ram_gb = hw["memory"]["total_gb"]
        self.cpu_cores = hw["cpu"]["threads"]

    def compute_dynamic_settings(self) -> dict:
        calculated_file_max = max(2097152, int(self.ram_gb * 100000))
        ulimit_nofile = min(calculated_file_max, 1048576) if self.ram_gb >= 16 else 655350

        if self.ram_gb < 8:
            somaxconn = 16384
            syn_backlog = 16384
        elif self.ram_gb < 32:
            somaxconn = 65535
            syn_backlog = 65535
        else:
            somaxconn = 131072
            syn_backlog = 131072

        if self.ram_gb >= 64:
            rmem_max = 67108864
            wmem_max = 67108864
            tcp_rmem = "4096 87380 67108864"
            tcp_wmem = "4096 65536 67108864"
        elif self.ram_gb >= 16:
            rmem_max = 16777216
            wmem_max = 16777216
            tcp_rmem = "4096 87380 16777216"
            tcp_wmem = "4096 65536 16777216"
        else:
            rmem_max = 8388608  
            wmem_max = 8388608
            tcp_rmem = "4096 87380 8388608"
            tcp_wmem = "4096 65536 8388608"

        min_free = int(min(max(65536, (self.ram_gb * 1024 * 1024) * 0.015), 1048576))

        return {
            "sysctl": {
                "fs.file-max": str(calculated_file_max),
                "net.core.somaxconn": str(somaxconn),
                "net.ipv4.tcp_max_syn_backlog": str(syn_backlog),
                "net.core.netdev_max_backlog": str(syn_backlog),
                "net.core.rmem_max": str(rmem_max),
                "net.core.wmem_max": str(wmem_max),
                "net.ipv4.tcp_rmem": tcp_rmem,
                "net.ipv4.tcp_wmem": tcp_wmem,
                "vm.min_free_kbytes": str(min_free),
                "vm.swappiness": "10" if self.ram_gb >= 8 else "30"
            },
            "limits_nofile": str(ulimit_nofile)
        }


class SystemTunerApplier:
    def __init__(self, profile_path: Path, hw: dict, dry_run: bool = False):
        self.profile_path = profile_path
        self.hw = hw
        self.dry_run = dry_run
        
        with open(profile_path, "r", encoding="utf-8") as f:
            self.profile = json.load(f)

        self.service_name = self.profile.get("service_name", "generic")
        self.sysctl_file = Path(f"/etc/sysctl.d/99-{self.service_name}-tuning.conf")
        self.limits_file = Path(f"/etc/security/limits.d/99-{self.service_name}-limits.conf")
        self.systemd_file = Path(f"/etc/systemd/system.conf.d/99-{self.service_name}-limits.conf")

    def _write_file(self, target_path: Path, content: str):
        if self.dry_run:
            print(f"\n[DRY-RUN] Target File: {target_path}")
            print(content.strip())
            return
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"[+] Written: {target_path}")

    def _run_cmd(self, cmd: list):
        if self.dry_run:
            print(f"[DRY-RUN] Command skipped: {' '.join(cmd)}")
            return
        subprocess.run(cmd, check=True)

    def apply(self, computed_values: dict):
        print(f"\n[*] Applying tuned values for profile: {self.service_name.upper()}")

        final_sysctl = self.profile.get("sysctl", {})
        final_sysctl.update(computed_values["sysctl"])

        lines = [f"# Dynamically generated for {self.service_name} based on Hardware Discovery\n"]
        for k, v in final_sysctl.items():
            lines.append(f"{k} = {v}\n")
        self._write_file(self.sysctl_file, "".join(lines))
        self._run_cmd(["sysctl", "--system"])

        dynamic_nofile = computed_values["limits_nofile"]
        limits_data = self.profile.get("limits", [
            {"domain": "*", "type": "soft", "item": "nofile", "value": dynamic_nofile},
            {"domain": "*", "type": "hard", "item": "nofile", "value": dynamic_nofile},
            {"domain": "root", "type": "soft", "item": "nofile", "value": dynamic_nofile},
            {"domain": "root", "type": "hard", "item": "nofile", "value": dynamic_nofile}
        ])
        
        lines = [f"# Dynamically generated limits for {self.service_name}\n"]
        for entry in limits_data:
            val = dynamic_nofile if entry.get("value") == "auto" else entry.get("value")
            lines.append(f"{entry['domain']}\t{entry['type']}\t{entry['item']}\t{val}\n")
        self._write_file(self.limits_file, "".join(lines))

        systemd_lines = ["[Manager]\n", f"DefaultLimitNOFILE={dynamic_nofile}\n"]
        self._write_file(self.systemd_file, "".join(systemd_lines))
        self._run_cmd(["systemctl", "daemon-reexec"])


def print_hardware_summary(hw: dict):
    print("=" * 65)
    print("             HARDWARE DISCOVERY & SPECS REPORT              ")
    print("=" * 65)
    
    cpu = hw["cpu"]
    print(f"\n[+] CPU Info:")
    print(f"  • Model:        {cpu['model']}")
    print(f"  • Architecture: {cpu['arch']}")
    print(f"  • Vendor:       {cpu['vendor']}")
    print(f"  • Cores/Thread: {cpu['cores']} Cores / {cpu['threads']} Threads")
    print(f"  • Current Freq: {cpu['freq_mhz']} MHz (Max: {cpu['max_freq_mhz']} MHz)")

    mem = hw["memory"]
    print(f"\n[+] Memory (RAM) Info:")
    print(f"  • Total Size:   {mem['total_gb']} GB")
    print(f"  • Brand/Vendor: {mem['brand']}")
    print(f"  • Speed:        {mem['speed']}")
    print(f"  • Form Factor:  {mem['form_factor']}")
    print(f"  • Memory Type:  {mem['type']}")

    print(f"\n[+] Storage Devices:")
    for d in hw["storage"]:
        print(f"  • Disk: {d['name']:<10} | Type: {d['type']:<8} | Size: {d['size']:<8} | FS: {d['fstype']:<8} | Mount: {d['mountpoint']}")

    print("=" * 65)


def main():
    parser = argparse.ArgumentParser(description="Adaptive Hardware-Aware Linux Server Tuner.")
    parser.add_argument("profile", type=Path, help="Path to base JSON profile (e.g. nginx.json, redis.json)")
    parser.add_argument("--dry-run", action="store_true", help="Display findings and changes without applying them.")
    args = parser.parse_args()

    if not args.dry_run and os.geteuid() != 0:
        print("[!] Fatal: This script requires root permissions (sudo).", file=sys.stderr)
        sys.exit(1)

    hw = HardwareDiscovery.collect_all()
    print_hardware_summary(hw)

    optimizer = AdaptiveOptimizer(hw)
    dynamic_values = optimizer.compute_dynamic_settings()

    print("\n[*] Dynamically Computed Settings (Adaptive):")
    print(f"  • Target Memory Scale : {hw['memory']['total_gb']} GB")
    print(f"  • fs.file-max         : {dynamic_values['sysctl']['fs.file-max']}")
    print(f"  • somaxconn / backlog : {dynamic_values['sysctl']['net.core.somaxconn']}")
    print(f"  • max TCP Buffer      : {dynamic_values['sysctl']['net.core.rmem_max']} bytes")
    print(f"  • vm.min_free_kbytes  : {dynamic_values['sysctl']['vm.min_free_kbytes']} KB")
    print(f"  • Limits (nofile)     : {dynamic_values['limits_nofile']}")

    applier = SystemTunerApplier(profile_path=args.profile, hw=hw, dry_run=args.dry_run)
    applier.apply(dynamic_values)

    status = "DRY-RUN SIMULATION COMPLETE" if args.dry_run else "ALL TUNINGS APPLIED SUCCESSFULLY"
    print(f"\n[✓] {status}\n")


if __name__ == "__main__":
    main()
