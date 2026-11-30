import os
import sys
import time
import platform
import shutil
import subprocess
import socket
import datetime

import psutil

try:
    import wmi  
    HAS_WMI = True
except ImportError:
    HAS_WMI = False


class C:
    RED = "\033[91m"
    YELLOW = "\033[93m"
    GREEN = "\033[92m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def icon(level):
    return {"crit": "🔴", "warn": "🟡", "ok": "🟢"}[level]


def check_disk():
    problems = []
    if platform.system() == "Windows":
        drives = [f"{d}:\\" for d in "CDEFGH" if os.path.exists(f"{d}:\\")]
    else:
        drives = ["/"]

    for d in drives:
        try:
            u = psutil.disk_usage(d)
        except Exception:
            continue
        if u.percent >= 95:
            problems.append(("crit", f"Диск {d} заполнен на {u.percent}% — критично"))
        elif u.percent >= 90:
            problems.append(("warn", f"Диск {d} заполнен на {u.percent}%"))
    if not problems:
        problems.append(("ok", "Диски в норме (<90%)"))
    return problems


def check_ram():
    vm = psutil.virtual_memory()
    if vm.percent >= 95:
        return [("crit", f"RAM {vm.percent}% — система может фризить")]
    if vm.percent >= 85:
        return [("warn", f"RAM {vm.percent}% — высоко")]
    return [("ok", f"RAM {vm.percent}% — норма")]


def check_cpu_load():
    samples = []
    for _ in range(10):
        samples.append(psutil.cpu_percent(interval=1))
    avg = sum(samples) / len(samples)
    if avg >= 90:
        return [("crit", f"CPU в среднем {avg:.0f}% за 10с — что-то грузит")]
    if avg >= 70:
        return [("warn", f"CPU в среднем {avg:.0f}% за 10с")]
    return [("ok", f"CPU в среднем {avg:.0f}% — норма")]


def check_runaway_processes():
    """Процессы, которые жрут CPU >50% дольше 5 минут."""
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "create_time"]):
        try:
            info = p.info
            cpu = info["cpu_percent"] or 0
            if cpu < 50:
                continue
            age = time.time() - (info["create_time"] or time.time())
            if age < 300:  
                continue
            procs.append((info["pid"], info["name"], cpu, age))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    procs.sort(key=lambda x: x[2], reverse=True)
    if not procs:
        return [("ok", "Процессов-паразитов не найдено")]
    out = []
    for pid, name, cpu, age in procs[:5]:
        out.append(("warn", f"{name} (pid {pid}) — {cpu:.0f}% CPU уже {age/60:.0f} мин"))
    return out


def check_temperature():
    if not hasattr(psutil, "sensors_temperatures"):
        return [("ok", "Датчики температуры недоступны")]
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return [("ok", "Датчики температуры недоступны")]

    if not temps:
        if HAS_WMI and platform.system() == "Windows":
            try:
                c = wmi.WMI(namespace="root\\wmi")
                t = c.MSAcpi_ThermalZoneTemperature()
                if t:
                    celsius = (t[0].CurrentTemperature / 10.0) - 273.15
                    if celsius >= 85:
                        return [("crit", f"Температура {celsius:.0f}°C — перегрев")]
                    if celsius >= 75:
                        return [("warn", f"Температура {celsius:.0f}°C — высоко")]
                    return [("ok", f"Температура {celsius:.0f}°C — норма")]
            except Exception:
                pass
        return [("ok", "Температура: пропущено (нет датчиков)")]

    out = []
    for name, entries in temps.items():
        for e in entries:
            if e.current is None:
                continue
            if e.current >= 85:
                out.append(("crit", f"{name}: {e.current:.0f}°C — перегрев"))
            elif e.current >= 75:
                out.append(("warn", f"{name}: {e.current:.0f}°C — высоко"))
    if not out:
        out.append(("ok", "Температуры в норме"))
    return out


def check_smart():
    """SMART через smartctl, если установлен."""
    if platform.system() == "Windows":
        if shutil.which("smartctl") is None:
            return [("ok", "smartctl не установлен — SMART пропущен")]
    else:
        if shutil.which("smartctl") is None:
            return [("ok", "smartctl не установлен — SMART пропущен")]

    disks = []
    if platform.system() == "Windows":
        for d in "CDEFG":
            if os.path.exists(f"{d}:\\"):
                disks.append(f"/dev/sd{chr(ord('a') + 'CDEFG'.index(d))}")
    else:
        try:
            out = subprocess.check_output(
                ["lsblk", "-dn", "-o", "NAME"], text=True
            ).split()
            disks = [f"/dev/{n}" for n in out if not n.startswith(("loop", "sr"))]
        except Exception:
            disks = []

    results = []
    for disk in disks[:4]:
        try:
            out = subprocess.check_output(
                ["smartctl", "-H", disk], text=True, stderr=subprocess.STDOUT
            )
            if "PASSED" in out:
                results.append(("ok", f"SMART {disk}: PASSED"))
            elif "FAILED" in out:
                results.append(("crit", f"SMART {disk}: FAILED — диск умирает"))
        except subprocess.CalledProcessError as e:
            txt = e.output or ""
            if "PASSED" in txt:
                results.append(("ok", f"SMART {disk}: PASSED"))
            elif "FAILED" in txt:
                results.append(("crit", f"SMART {disk}: FAILED"))
    if not results:
        return [("ok", "SMART не удалось прочитать")]
    return results


def check_network():
    results = []
    gateway = None
    try:
        if platform.system() == "Windows":
            out = subprocess.check_output(
                ["ipconfig"], text=True, errors="ignore"
            )
            for line in out.splitlines():
                if "Default Gateway" in line or "Основной шлюз" in line:
                    parts = line.split(":")
                    if len(parts) == 2 and parts[1].strip():
                        gateway = parts[1].strip()
                        break
        else:
            out = subprocess.check_output(
                ["ip", "route"], text=True
            )
            for line in out.splitlines():
                if line.startswith("default"):
                    gateway = line.split()[2]
                    break
    except Exception:
        pass

    def ping(host):
        try:
            param = "-n" if platform.system() == "Windows" else "-c"
            subprocess.check_output(
                ["ping", param, "2", host],
                stderr=subprocess.DEVNULL, timeout=5,
            )
            return True
        except Exception:
            return False

    if gateway and not ping(gateway):
        results.append(("crit", f"Шлюз {gateway} не пингуется — сеть упала"))
    elif gateway:
        results.append(("ok", f"Шлюз {gateway} доступен"))

    if not ping("8.8.8.8"):
        results.append(("warn", "8.8.8.8 не пингуется — нет интернета?"))
    else:
        results.append(("ok", "Интернет доступен"))

    return results


def check_battery():
    if not hasattr(psutil, "sensors_battery"):
        return []
    b = psutil.sensors_battery()
    if b is None:
        return [("ok", "Батареи нет (десктоп)")]
    out = [("ok", f"Батарея: {b.percent:.0f}%"
             + (" (заряжается)" if b.power_plugged else ""))]
    if platform.system() == "Windows":
        try:
            path = os.path.join(os.environ.get("TEMP", "."), "battery-report.html")
            subprocess.run(
                ["powercfg", "/batteryreport", "/output", path],
                check=True, capture_output=True, timeout=15,
            )
            if os.path.exists(path):
                with open(path, encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                import re
                m = re.search(r"DESIGN CAPACITY.*?([\d,]+)\s*mWh", txt, re.S)
                n = re.search(r"FULL CHARGE CAPACITY.*?([\d,]+)\s*mWh", txt, re.S)
                if m and n:
                    design = int(m.group(1).replace(",", ""))
                    full = int(n.group(1).replace(",", ""))
                    wear = 100 - (full / design * 100)
                    if wear >= 40:
                        out.append(("crit", f"Износ батареи {wear:.0f}% — пора менять"))
                    elif wear >= 25:
                        out.append(("warn", f"Износ батареи {wear:.0f}%"))
                    else:
                        out.append(("ok", f"Износ батареи {wear:.0f}%"))
                os.remove(path)
        except Exception:
            pass
    return out


def run_all():
    checks = [
        ("Диск", check_disk),
        ("RAM", check_ram),
        ("CPU", check_cpu_load),
        ("Процессы", check_runaway_processes),
        ("Температура", check_temperature),
        ("SMART", check_smart),
        ("Сеть", check_network),
        ("Батарея", check_battery),
    ]
    return [(name, fn()) for name, fn in checks]


def print_report(results):
    print(f"\n{C.BOLD}=== ДИАГНОСТИКА ПК — {datetime.datetime.now():%d.%m.%Y %H:%M} ==={C.RESET}")
    print(f"{C.CYAN}Хост: {socket.gethostname()} | "
          f"OS: {platform.system()} {platform.release()}{C.RESET}\n")

    stats = {"crit": 0, "warn": 0, "ok": 0}
    for name, items in results:
        print(f"{C.BOLD}▸ {name}{C.RESET}")
        for level, msg in items:
            stats[level] += 1
            color = {"crit": C.RED, "warn": C.YELLOW, "ok": C.GREEN}[level]
            print(f"  {icon(level)} {color}{msg}{C.RESET}")
        print()

    print(f"{C.BOLD}Итог:{C.RESET} "
          f"{icon('crit')} {stats['crit']}  "
          f"{icon('warn')} {stats['warn']}  "
          f"{icon('ok')} {stats['ok']}\n")

    return stats


def main():
    if sys.version_info < (3, 8):
        print("Нужен Python 3.8+")
        sys.exit(1)
    results = run_all()
    print_report(results)


if __name__ == "__main__":
    main()
