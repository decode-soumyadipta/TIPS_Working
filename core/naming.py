"""Consistent output names.

Every result is named  <Process>_<key parameters>_<input layer name>

* the process comes first, written with a capital first letter only
  ("Celsius", "Aggregate", "Hotspot-z");
* the key parameters that change the result follow, joined with hyphens
  ("mean-f3", "r5", "e0.92-w10.9"), so the same tool run with other
  settings gets another, readable name;
* the input layer name follows unchanged, so lineage is visible
  ("Aggregate_mean-f3_Celsius_thermal_scene").

Tools that write several products insert the product after the process
("Hotspot-z_r5_thermal_scene", "Hotspot-class_r5_thermal_scene").
Repeated runs with identical settings still never overwrite: the path
manager appends _1, _2 ... at the end.
"""
import re


def _clean(s):
    s = re.sub(r"[^A-Za-z0-9.\-]+", "-", str(s)).strip("-.")
    return re.sub(r"-{2,}", "-", s)


def num(v, digits=2):
    """Compact number for a name: 3 -> '3', 2.50 -> '2.5', 0.9200 -> '0.92'."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return _clean(v)
    s = ("%." + str(digits) + "f") % f
    return s.rstrip("0").rstrip(".") if "." in s else s


def process_label(process):
    """'noise-guided' / 'Hot spot' -> 'Noise-guided' / 'Hot-spot' (first letter only)."""
    p = _clean(str(process).replace("_", "-"))
    return p[:1].upper() + p[1:].lower() if p else "Result"


def stem(process, input_name, *params):
    """Build '<Process>_<p1-p2>_<input>'. Empty parameters are skipped."""
    parts = [process_label(process)]
    ps = [_clean(p) for p in params if p not in (None, "")]
    ps = [p for p in ps if p]
    if ps:
        parts.append("-".join(ps))
    name = str(input_name or "").strip()
    if name:
        parts.append(name)
    return "_".join(parts)


def tagged(prefix, tag):
    """Insert a product tag after the process: '/d/Hotspot_r5_x' + 'z' -> '/d/Hotspot-z_r5_x'."""
    import os
    d, base = os.path.split(str(prefix))
    head, sep, rest = base.partition("_")
    return os.path.join(d, head + "-" + _clean(tag).lower() + sep + rest)
