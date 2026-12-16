"""Goggles device layer: detection, DUML service mode, adb, SELinux, firmware.

This package and :mod:`opendj.platform` are the parts of the Companion that talk to the
hardware. It is a
faithful port of the verified device logic from **Shramko Goggles Link**
(AGPL-3.0); the DUML "enable ADB" plan is grounded in **grom-labs/toolya**.
Protocol constants (the enable packet, CRC parameters, the device gate, the
SELinux address table) are preserved exactly — see RE.md for provenance and
which values are verified-upstream vs. pending live validation.

Device-safety invariants enforced here (never relaxed):

1. Only a device identified as **DJI Goggles 3 (zv902)** is ever sent anything
   beyond an identity request, and only ``e3t_zv902`` passes the adb gate.
2. Nothing here writes to ``/system`` or ``/vendor``: the ROTORLINK platform's ``rld``
   owns ``/vendor/rotorlink`` (the one exception, the removal of the 0.4 runtime's
   files by name, is :mod:`opendj.platform.legacy`).
3. The check only reads; SELinux is switched by the platform
   (:mod:`opendj.platform.rld`), never by a kernel-memory scan.
"""
