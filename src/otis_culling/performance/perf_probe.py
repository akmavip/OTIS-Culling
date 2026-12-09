"""Read Windows DXGI adapter identity/budgets, without WMI VRAM truncation."""
from __future__ import annotations
import ctypes as C
import hashlib
import json
import platform
import sys
import uuid
from dataclasses import dataclass, asdict


class GUID(C.Structure):
    _fields_ = [("data", C.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls((C.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))


class LUID(C.Structure):
    _fields_ = [("low", C.c_uint32), ("high", C.c_int32)]


class DESC1(C.Structure):
    _fields_ = [("description", C.c_wchar * 128), ("vendor", C.c_uint32),
                ("device", C.c_uint32), ("subsystem", C.c_uint32), ("revision", C.c_uint32),
                ("dedicated_video", C.c_size_t), ("dedicated_system", C.c_size_t),
                ("shared_system", C.c_size_t), ("luid", LUID), ("flags", C.c_uint32)]


class MEMORY_INFO(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in ("budget", "current_usage",
                                               "available_for_reservation", "current_reservation")]


def _method(ptr, index, result, *args):
    table = C.cast(ptr, C.POINTER(C.POINTER(C.c_void_p))).contents
    return C.WINFUNCTYPE(result, C.c_void_p, *args)(table[index])


def _release(ptr):
    if ptr:
        _method(ptr, 2, C.c_uint32)(ptr)


def _budget(adapter):
    other = C.c_void_p()
    iid = GUID.parse("645967a4-1392-4310-a798-8053ce3e93fd")
    try:
        if _method(adapter, 0, C.c_long, C.POINTER(GUID), C.POINTER(C.c_void_p))(
                adapter, C.byref(iid), C.byref(other)) < 0:
            return None
        info = MEMORY_INFO()
        if _method(other, 14, C.c_long, C.c_uint32, C.c_uint32, C.POINTER(MEMORY_INFO))(
                other, 0, 0, C.byref(info)) < 0:
            return None
        return {name: int(getattr(info, name)) for name, _ in info._fields_}
    finally:
        _release(other)


def dxgi_adapters():
    if sys.platform != "win32":
        return []
    factory = C.c_void_p()
    iid = GUID.parse("770aae78-f26f-4dba-a829-253c83d1b387")
    try:
        func = C.WinDLL("dxgi.dll").CreateDXGIFactory1
        func.argtypes = [C.POINTER(GUID), C.POINTER(C.c_void_p)]
        func.restype = C.c_long
        if func(C.byref(iid), C.byref(factory)) < 0:
            return []
        rows = []
        enum = _method(factory, 12, C.c_long, C.c_uint32, C.POINTER(C.c_void_p))
        for index in range(32):
            adapter = C.c_void_p()
            if enum(factory, index, C.byref(adapter)) < 0:
                break
            try:
                desc = DESC1()
                if _method(adapter, 10, C.c_long, C.POINTER(DESC1))(adapter, C.byref(desc)) < 0:
                    continue
                rows.append(dict(index=index, name=desc.description.strip(), vendor=int(desc.vendor),
                    device=int(desc.device), subsystem=int(desc.subsystem), revision=int(desc.revision),
                    luid=f"{desc.luid.high & 0xffffffff:08x}:{desc.luid.low:08x}",
                    software=bool(desc.flags & 2), dedicated_video_bytes=int(desc.dedicated_video),
                    shared_system_bytes=int(desc.shared_system), local_memory=_budget(adapter)))
            finally:
                _release(adapter)
        return rows
    except (OSError, ValueError, AttributeError):
        return []
    finally:
        _release(factory)


def driver_versions():
    if sys.platform != "win32":
        return []
    import winreg
    rows = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}") as root:
            for index in range(min(winreg.QueryInfoKey(root)[0],128)):
                name=winreg.EnumKey(root,index)
                if not name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root,name) as key:
                        vals=[str(winreg.QueryValueEx(key,k)[0]) for k in ("DriverDesc","DriverVersion","MatchingDeviceId")]
                        rows.append(vals)
                except OSError:
                    continue
    except OSError:
        pass
    return sorted(rows)


def probe():
    import psutil
    import onnxruntime as ort
    m=psutil.virtual_memory()
    adapters=dxgi_adapters()
    stable_adapters=[{k:v for k,v in row.items() if k not in ("local_memory","luid")} for row in adapters]
    stable=dict(cpu=platform.processor(), physical=psutil.cpu_count(logical=False),
        logical=psutil.cpu_count(logical=True), total_ram_bytes=m.total, adapters=stable_adapters,
        drivers=driver_versions(), ort_version=ort.__version__, providers=ort.get_available_providers())
    fingerprint=hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()
    return {**stable,"adapters":adapters,"available_ram_bytes":m.available,
            "fingerprint":fingerprint}
