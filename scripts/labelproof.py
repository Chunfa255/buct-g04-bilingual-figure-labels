#!/usr/bin/env python3
"""Render a verified label-only edit. Inputs are local, never fetched."""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import math
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata as ud

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont
from fontTools.ttLib import TTFont
from lxml import etree as ET

VERSION = "1.6-rc2"
SVG = "{http://www.w3.org/2000/svg}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
LANGUAGES = {"zh": ["zh"], "en": ["en"], "bilingual": ["zh", "en"],
             "zh-en": ["zh", "en"], "en-zh": ["en", "zh"]}
MAX_PIXELS = 16_000_000
class Problem(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code

def check(ok, code, message):
    if not ok:
        raise Problem(code, message)

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def pairs(items):
    seen = {}
    for key, val in items:
        check(key not in seen, "duplicate_key", f"Duplicate JSON key: {key}")
        seen[key] = val
    return seen

def load(path):
    obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs)
    check(isinstance(obj, dict), "invalid_input", f"Expected an object in {path.name}")
    return obj

def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")

def integer(n, low, high, field):
    check(type(n) is int and low <= n <= high, "invalid_input", f"{field} must be {low}..{high}")
    return n

def text(s, field):
    check(isinstance(s, str) and s.strip() and len(s) <= 512 and
          not any(ud.category(c).startswith("C") for c in s),
          "invalid_text", f"{field}: expected 1..512 printable characters on one line")
    return s

def box(b, size, name):
    check(isinstance(b, list) and len(b) == 4 and all(type(k) is int for k in b),
          "bad_box", f"{name} requires integer [x,y,width,height]")
    x, y, w, h = b
    check(0 <= x < x+w <= size[0] and 0 <= y < y+h <= size[1],
          "bad_box", f"{name} outside image or empty")
    return (x, y, x+w, y+h)

def intersect(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

def color(value):
    check(isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value),
          "invalid_color", "Use an explicit #RRGGBB color")
    return ImageColor.getrgb(value)

def run(args, env=None):
    try:
        result = subprocess.run(args, capture_output=True, timeout=40, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Problem("dependency_error", f"{args[0]}: {exc}") from exc
    check(result.returncode == 0, "render_error",
          f"{args[0]}: {result.stderr.decode('utf-8', 'replace')[-380:]}")
    return result.stdout.decode("utf-8").strip()

class MixedMetrics:
    """Split runs by actual character coverage. Rendering is still checked after layout."""
    def __init__(self, primary, fallback, coverage):
        self.primary,self.fallback,self.coverage=primary,fallback,coverage
    def runs(self,s):
        from itertools import groupby
        for use_primary,chars in groupby(s,key=lambda c:ord(c) in self.coverage):
            yield self.primary if use_primary else self.fallback,"".join(chars)
    def getlength(self,s):
        return sum(f.getlength(t) for f,t in self.runs(s))
    def positioned(self, s):
        # Round the cumulative advance once per origin, never each run width.
        advance = 0.0
        for font, part in self.runs(s):
            yield round(advance), font, part
            advance += font.getlength(part)
    def getbbox(self,s,anchor):
        boxes=[]
        for x,f,t in self.positioned(s):
            l,u,r,b=f.getbbox(t,anchor=anchor)
            boxes.append((x+l,u,x+r,b))
        return (math.floor(min(m[0] for m in boxes)),min(m[1] for m in boxes),
                math.ceil(max(m[2] for m in boxes)),max(m[3] for m in boxes))

class Face:
    """Resolve the exact family and verify its Unicode cmap before typesetting."""
    def __init__(self, spec):
        self.family = text(spec["family"], "font.family")
        check(re.fullmatch(r"[\w .-]+", self.family), "font", "Use a plain font family name")
        resolved = run(["fc-match", "-f", "%{file}\n%{index}\n%{family}", "--", self.family])
        check(len(resolved.splitlines()) == 3, "font_missing", self.family)
        path, index, families = resolved.splitlines()
        check(self.family.casefold() in [x.strip().casefold() for x in families.split(",")],
              "font_missing", f"Requested {self.family}, system substituted {families}")
        self.path, self.index = path, int(index)
        with TTFont(path, fontNumber=self.index, lazy=True) as f:
            self.coverage = set(f.getBestCmap())
        self.sizes = {}
        self.meta = {"family":self.family, "index":self.index, "sha256":digest(Path(path))}
        self.fallback=None
        if "fallback" in spec:
            self.fallback=Face({"family":spec["fallback"]})
            self.meta["fallback"]=self.fallback.meta
            self.family+=", "+self.fallback.family
    def verify(self, s):
        missing = sorted({f"{c} U+{ord(c):04X}" for c in s if ord(c) not in self.coverage and not (self.fallback and ord(c) in self.fallback.coverage)})
        check(not missing, "missing_glyph", f"{self.family} lacks {', '.join(missing)}")
    def font(self, size):
        if size not in self.sizes:
            self.sizes[size] = ImageFont.truetype(self.path, size, index=self.index)
            if self.fallback:
                self.sizes[size]=MixedMetrics(self.sizes[size],self.fallback.font(size),self.coverage)
        return self.sizes[size]

# Refuse to split scientific expressions at internal spaces, e.g. (2.0 ± 0.1) ms.
CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
NUM = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
# Only recognized units bind across spaces. A free English noun after
# a number is a valid line start, e.g. "pH = 7.4 buffer".
UNIT = (
    r"(?:%|‰|°[CF]?|℃|Å|mmHg|rpm|ppm|ppb|a\.u\.|min|hr|h|day|days|"
    r"(?:da|[qryzafpnumµμcdhkMGTPEZYRQ])?"
    r"(?:mol|kat|rad|sr|Hz|Pa|Wb|Bq|Gy|Sv|eV|Da|bar|cal|atm|"
    r"[mgslLAKVWJNCFTSHMΩ]))"
    r"(?:[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\^?[+−-]?\d+)?"
)
EXPRESSION = re.compile(
    # Avoid starting in an identifier such as p53 or IL-6. Keep the final
    # Han character with a comparison, without locking its entire prefix.
    r"(?<![A-Za-z0-9_])(?<![A-Za-z][+−-])"
    rf"(?:(?:[A-Za-zΑ-Ωα-ω_][A-Za-zΑ-Ωα-ω_0-9]*|{CJK.pattern})? *[=≈<>≤≥] *)?"
    rf"[（(]?{NUM}(?: *± *{NUM})?[）)]?"
    r"(?: *× *10(?:[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|\^[+−-]?\d+))?"
    rf"(?: *{UNIT}(?:[./·]{UNIT})*(?![A-Za-zµμΩÅ]))?"
)

def breaks(s):
    locked = set()
    for match in EXPRESSION.finditer(s):
        locked.update(range(match.start()+1, match.end()))
    points = [0]
    for i in range(1, len(s)):
        prev, cur = s[i-1:i+1]
        if i in locked or cur in "，。；、！？：）〉】.,:;!?)]°%" or prev in "《（【([":
            continue
        if cur.isspace() or ud.combining(cur):
            continue
        if prev == " " or CJK.match(prev) or CJK.match(cur):
            points.append(i)
    return points + [len(s)]

def wrap(s, font, available, max_lines):
    """Minimize raggedness among solutions with the fewest lines, retaining boundary spaces."""
    if font.getlength(s.rstrip(" ")) <= available:
        return [s] if max_lines >= 1 else None
    points = breaks(s)
    measure = lru_cache(maxsize=4096)(font.getlength)
    best = {0:(0, [])}
    for _ in range(max_lines):
        nxt = {}
        for start, (cost, lines) in best.items():
            for end in points:
                if end <= start:
                    continue
                span = s[start:end]
                if not span.strip():
                    continue
                width = measure(span.rstrip(" "))
                if width > available:
                    break
                score = cost + (available-width)**2
                # Prefer nearby spaces over splitting adjacent Han characters.
                if end<len(s) and CJK.match(s[end-1]) and CJK.match(s[end]):
                    score += measure(s[end-1:end+1])**2
                if end not in nxt or score < nxt[end][0]:
                    nxt[end] = score, lines + [span]
        if len(s) in nxt:
            return nxt[len(s)][1]
        if not nxt:
            break
        best = nxt
    return None

def layout(label, langs, face, spec, bounds):
    left, top, right, bottom = bounds
    pad = integer(label.get("padding", 6), 2, 100, "padding")
    width, height = right-left-2*pad, bottom-top-2*pad
    small = integer(label.get("min_size",spec["min_size"]), 6, 500, "min_size")
    large = integer(label.get("max_size",spec["max_size"]), small, 500, "max_size")
    align = label.get("align", "center")
    check(align in {"left","center","right"}, "alignment", "Unknown alignment")
    content = [(tag, text(label[tag], f"{label['id']}.{tag}")) for tag in langs]
    for _, s in content:
        face.verify(s)
    for size in range(large, small-1, -1):
        font = face.font(size)
        lines = []
        max_lines = min(12, int(height / size) + 1)
        for tag, s in content:
            pieces = wrap(s, font, width-2, max_lines-len(lines))
            if not pieces:
                break
            lines.extend((tag, piece) for piece in pieces)
        else:
            step = math.ceil(1.32*size)
            metrics = [font.getbbox(piece.rstrip(" "), anchor="ls") for _, piece in lines]
            low = min(i*step+m[1] for i,m in enumerate(metrics))
            high = max(i*step+m[3] for i,m in enumerate(metrics))
            if high-low > height or any(m[2]-m[0] > width for m in metrics):
                continue
            base = (top + bottom - high - low)//2
            out = []
            for i, ((tag, piece), (x0,y0,x1,y1)) in enumerate(zip(lines,metrics)):
                x = {"center": (left+right-x0-x1)//2, "left": left+pad-x0,
                     "right": right-pad-x1}[align]
                out.append({"lang":tag, "text":piece, "x":x, "y":base+i*step})
            check(all("".join(row["text"] for row in out if row["lang"] == tag) == s
                      for tag,s in content), "text_mismatch", label["id"])
            return {"size":size, "lines":out, "requested":dict(content)}
    raise Problem("no_fit", f"{label['id']}: cannot fit full text at or above {small}px")

def svg_source(path):
    raw = path.read_bytes()
    check(len(raw) <= 8_000_000, "unsupported_svg", "SVG exceeds 8 MB")
    root = ET.fromstring(raw, ET.XMLParser(resolve_entities=False, no_network=True,
                                         load_dtd=False, remove_pis=True))
    check(root.tag == SVG+"svg" and not root.getroottree().docinfo.doctype,
          "unsupported_svg", "Expected a static SVG without a DTD")
    allowed = set("svg g rect path circle ellipse line polyline polygon text tspan defs marker "
                  "linearGradient radialGradient stop clipPath title desc metadata".split())
    ids = {}
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        check(el.tag in {SVG+x for x in allowed}, "unsupported_svg", f"Check SVG tag {el.tag}")
        for key, val in el.attrib.items():
            local = ET.QName(key).localname.lower()
            check(not local.startswith("on") and local not in ("href","base","src") and
                  not re.search(r"url\s*\(\s*(?!#)|@import|\\|/\*", val, re.I),
                  "unsupported_svg", f"External or dynamic SVG attribute: {local}")
        if "id" in el.attrib:
            name = el.get("id")
            check(name not in ids, "duplicate_id", name)
            ids[name] = el
    size = []
    for k in ("width", "height"):
        val = root.get(k,"").removesuffix("px")
        check(val.isdigit(), "unsupported_svg", f"Expected integer pixel {k}")
        size.append(integer(int(val),1,16000,k))
    if "viewBox" in root.attrib:
        view = [float(q) for q in re.split(r"[,\s]+", root.get("viewBox").strip())]
        check(view == [0,0,*size], "unsupported_svg","viewBox must match pixel coordinates")
    check(math.prod(size) <= MAX_PIXELS, "image_size", "Image too large")
    return root, ids, tuple(size)

def translation(node, enabled, err):
    """Resolve only explicit 2D translations in the outermost pixel frame."""
    tx,ty = 0.0,0.0
    n = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
    for el in [node,*node.iterancestors()]:
        if "transform" not in el.attrib:
            continue
        m = re.fullmatch(r"\s*translate\(\s*("+n+r")(?:(?:\s*,\s*|\s+)("+n+r"))?\s*\)\s*",el.get("transform"))
        check(enabled and m and el.tag in (SVG+"text", SVG+"g") and shutil.which("inkscape"),
              err, "Only opt-in text/group translations measured by Inkscape are supported")
        tx += float(m[1]); ty += float(m[2] or 0)
        check(max(abs(tx),abs(ty))<=100000,"unverified_position","Translation out of range")
    return tx,ty

def target(ids, item):
    el = ids.get(item["id"])
    check(el is not None and el.tag == SVG+"text", "missing_target", item["id"])
    check(all(c.tag == SVG+"tspan" for c in el.iterdescendants()),
          "unsupported_svg","Target text contains non-tspan children")
    old = "".join(el.itertext())
    check(old == item["before"], "source_mismatch",
          f"{item['id']}: source text {old!r} differs from the stated original")
    shift=translation(el,item.get("allow_translation",False),"unsupported_svg")
    if any(shift):
        item["translation_xy"]=list(shift)
    for node in [el, *el.iterancestors()]:
        check(not any(key in node.attrib for key in ("clip-path","mask","filter"))
              and not re.search(r"(transform|clip-path|mask|filter)\s*:", node.get("style",""),re.I),
              "unsupported_svg",f"{item['id']}: transformed or masked label")
    return el

def replace(el, record, family):
    transform=el.get("transform")
    tx,ty=record.get("translation_xy",(0,0))
    el.clear(keep_tail=True)
    if transform is not None:
        el.set("transform",transform)
    el.set("id",record["id"])
    el.set(XML_SPACE, "preserve")
    for k, v in {"fill":record["fill"], "font-family":family, "font-size":str(record["size"]),
                 "text-anchor":"start", "stroke":"none", "font-style":"normal",
                 "font-weight":"normal","letter-spacing":"normal","word-spacing":"normal"}.items():
        el.set(k,v)
    for row in record["lines"]:
        span = ET.SubElement(el, SVG+"tspan", x=str(row["x"]-tx), y=str(row["y"]-ty))
        span.set("{http://www.w3.org/XML/1998/namespace}lang",row["lang"])
        span.text = row["text"]

def save_svg(root,path):
    path.write_bytes(ET.tostring(root,encoding="UTF-8",xml_declaration=True))

def render_env(folder):
    return dict(os.environ, INKSCAPE_PROFILE_DIR=str(folder/"inkscape"),
                XDG_CACHE_HOME=str(folder/"cache"), LC_NUMERIC="C")

def query_extents(source, folder):
    extents = {}
    if shutil.which("inkscape"):
        raw = run(["inkscape","--query-all",str(source)],render_env(folder))
        for row in raw.splitlines():
            fields = row.rsplit(",",4)
            if len(fields) == 5:
                check(fields[0] not in extents, "unverified_position", "Duplicate geometry query key")
                extents[fields[0]] = [float(value) for value in fields[1:]]
    return extents

def map_positions(source, nodes, records, areas, folder):
    """A union mask alone would miss two labels exchanging positions."""
    extents = query_extents(source,folder)
    for node,rec,(left,top,right,bottom) in zip(nodes,records,areas):
        key = rec["id"]
        if key in extents:
            x,y,w,h = extents[key]
            check(left-0.5 <= x < x+w <= right+0.5 and top-0.5 <= y < y+h <= bottom+0.5,
                  "source_position",f"{key}: original glyph bounds are outside assigned box")
            rec["original_extent_xywh"] = extents[key]
        else:
            check("translation_xy" not in rec,"unverified_position","Missing measured translation")
            # This fallback is conservative for complex spans with independent origins.
            anchor = node[0] if len(node) and not node.text else node
            try:
                x = float(anchor.get("x",node.get("x","")).removesuffix("px"))
                y = float(anchor.get("y",node.get("y","")).removesuffix("px"))
            except ValueError as exc:
                raise Problem("source_position",f"{key}: cannot locate original anchor") from exc
            check(left <= x <= right and top <= y <= bottom, "source_position",key)
            rec["original_anchor_xy"] = [x,y]

def render(svg, png, size, folder):
    env = render_env(folder)
    if shutil.which("inkscape"):
        run(["inkscape", str(svg), "--export-area-page","--export-type=png",
             "--export-filename="+str(png)], env)
        engine = "Inkscape"
    elif shutil.which("rsvg-convert"):
        run(["rsvg-convert","-o",str(png),str(svg)], env)
        engine = "librsvg"
    else:
        raise Problem("dependency_error","SVG requires Inkscape or rsvg-convert")
    with Image.open(png) as im:
        check(im.format=="PNG" and im.size == size, "render_error", "Unexpected image format or size")
        return im.convert("RGBA"), engine

def diff(a,b):
    delta = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA")).split()
    mask = delta[0]
    for channel in delta[1:]:
        mask = ImageChops.lighter(mask,channel)
    return mask.point(lambda v: 255 if v else 0)

def outside_pixels(mask, bounds):
    remaining = mask.copy()
    for b in bounds:
        remaining.paste(0,b)
    return remaining.histogram()[255]

def solid(region):
    return all(lo == hi for lo,hi in region.getextrema())

def luminance(rgb):
    linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in (c/255 for c in rgb[:3])]
    return sum(x*y for x,y in zip(linear,(.2126,.7152,.0722)))

def inspect_ink(record, bounds, old_mask, ink_mask, blank, final):
    old = old_mask.crop(bounds).getbbox()
    ink = ink_mask.crop(bounds).getbbox()
    check(old, "source_invisible", f"{record['id']}: no old ink in box")
    check(ink, "no_ink", f"{record['id']}: new label not visible")
    x, y, r, b = bounds
    check(min(ink[0],ink[1],r-x-ink[2],b-y-ink[3])>=1, "overflow", record["id"])
    check(solid(blank.crop(bounds)), "busy_background",
          f"{record['id']}: box overlaps a graphic or nonuniform background")
    record["ink_box_xyxy"] = [ink[0]+x,ink[1]+y,ink[2]+x,ink[3]+y]
    # Inspect actual rendered rows: need visible pixels for every line plus a blank separator.
    projection = ink_mask.crop(bounds).getprojection()[1]
    rows = record["lines"]
    cuts = [0]
    for i in range(1,len(rows)):
        center = rows[i-1]["y"] - y + round(record["size"]*0.25)
        radius = max(1,round(record["size"]*0.18))
        choices = [k for k in range(max(0,center-radius),min(len(projection),center+radius+1))
                   if not projection[k]]
        check(choices, "line_collision",f"{record['id']}: lines {i} and {i+1} lack a gap")
        cuts.append(min(choices,key=lambda k:abs(k-center)))
    cuts.append(len(projection))
    for i,(start,end) in enumerate(zip(cuts,cuts[1:])):
        check(any(projection[start:end]),"no_ink",f"{record['id']}: invisible line {i+1}")
    record["visible_lines_checked"] = len(rows)
    bg = blank.getpixel((x,y))
    if len(bg)==3:
        bg = (*bg,255)
    # Conservative warning on peak rendered contrast, independent of nominal fill.
    if bg[3] == 255:
        back = luminance(bg)+.05
        palette = final.crop(bounds).convert("RGB").getcolors(maxcolors=8192)
        if palette:
            peak = max(max(back,val)/min(back,val) for val in (luminance(c)+.05 for _,c in palette))
            record["peak_contrast"] = round(peak,3)
    record["layout_checked"] = True

def locate_anonymous(root, ids, records, areas, folder, original):
    """Match full text against an explicit box. Probe IDs never enter the source or output."""
    wanted = {r["before"] for r in records if r.get("match") == "exact_box"}
    if not wanted:
        return {}
    check(shutil.which("inkscape"), "unverified_position", "Anonymous labels require Inkscape")
    probe = copy.deepcopy(root)
    groups = {s:[] for s in wanted}
    occupied = set(ids) | {r["id"] for r in records if "id" in r}
    for index,node in enumerate(probe.iter(SVG+"text")):
        literal = "".join(node.itertext())
        if literal not in groups:
            continue
        # Only directly positioned, horizontal text in the verified pixel frame.
        for attr in ("x","y"):
            check(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:px)?",node.get(attr,"")),
                  "unverified_position",f"text[{index}] needs a single numeric {attr}")
        translation(node,records[0].get("allow_translation",False),"unverified_position")
        chain = [node,*node.iterancestors(),*node.iterdescendants()]
        for element in chain:
            check(element.tag in (SVG+"g",SVG+"text",SVG+"tspan") or element is probe,
                  "unverified_position",f"text[{index}]: unsupported context")
            check(element.tag!=SVG+"tspan" or "transform" not in element.attrib,"unverified_position","Transformed tspan")
            blocked = ("rotate","clip-path","filter","mask","dx","dy",
                       "writing-mode","textLength","lengthAdjust")
            check(not any(k in element.attrib for k in blocked) and
                  not re.search(r"(?:^|;)\s*(?:transform|rotate|filter|clip-path|mask|writing-mode|x|y|dx|dy)\s*:",
                                element.get("style",""),re.I),
                  "unverified_position",f"text[{index}]: nontrivial coordinates")
            if element.tag == SVG+"tspan":
                check(not {"x","y"}.intersection(element.attrib),
                      "unverified_position",f"text[{index}]: independently positioned span")
        original_id = node.get("id")
        if original_id is None:
            key = f"lp-tmp-{index}"
            while key in occupied:
                key += "-x"
            node.set("id",key)
            occupied.add(key)
        else:
            key = original_id
        groups[literal].append((index,key,original_id))
    for literal,candidates in groups.items():
        check(candidates,"no_exact_text",f"No exact text node for {literal!r}")
    path = folder/"probe.svg"
    save_svg(probe,path)
    measured = query_extents(path,folder)
    picked = {}
    for rec,bounds in zip(records,areas):
        if rec.get("match") != "exact_box":
            continue
        matches = []
        candidates = groups[rec["before"]]
        for index,key,old_id in candidates:
            geom = measured.get(key)
            check(geom and all(math.isfinite(v) for v in geom) and geom[2]>0 and geom[3]>0,
                  "unverified_position",f"text[{index}] has no measurable extent")
            x,y,w,h = geom
            if not intersect((x,y,x+w,y+h),bounds):
                continue
            check(bounds[0]<=x and x+w<=bounds[2] and bounds[1]<=y and y+h<=bounds[3],
                  "partial_target",f"text[{index}] crosses the authorized boundary")
            matches.append((index,key,old_id,geom))
        label_ref = rec.get("request_id") or f"label[{rec['source_index']}]"
        check(matches,"outside_target",f"{label_ref}: no exact match inside authorized box")
        check(len(matches)==1,"ambiguous_target",f"{label_ref}: {len(matches)} exact matches in box")
        index,key,old_id,geom = matches[0]
        check(old_id is None,"id_required",f"text[{index}] has an ID, use the strict interface")
        check(index not in picked,"ambiguous_target","A node cannot be allocated twice")
        picked[index] = rec
        rec.update({"id":key,"svg_text_index":index,"exact_candidates":len(candidates),
                    "matches_in_box":1,"original_extent_xywh":geom})
    temporary,_ = render(path,folder/"probe.png",original.size,folder)
    check(not diff(original,temporary).getbbox(),"probe_changed","Temporary IDs altered rendering")
    return picked

def vector(source, svg_data, records, areas, face, folder, out):
    root,ids,size = svg_data
    strict = [(target(ids,r),r,b) for r,b in zip(records,areas) if "match" not in r]
    if strict:
        strict_nodes,strict_records,strict_areas = zip(*strict)
        map_positions(source,strict_nodes,strict_records,strict_areas,folder)
    original,engine = render(source,folder/"original.png",size,folder)
    selected = locate_anonymous(root,ids,records,areas,folder,original)
    for index,node in enumerate(root.iter(SVG+"text")):
        if index in selected:
            key = selected[index]["id"]
            node.set("id",key)
            ids[key] = node
    nodes = [target(ids,rec) for rec in records]
    clean = copy.deepcopy(root)
    for rec in records:
        node = clean.find(".//"+SVG+"text[@id='"+rec["id"]+"']")
        node.getparent().remove(node)
    save_svg(clean, folder/"clean.svg")
    blank,_ = render(folder/"clean.svg",folder/"clean.png",size,folder)
    for el,rec in zip(nodes,records):
        replace(el,rec,face.family)
        if "match" in rec:
            del el.attrib["id"]
    save_svg(root,out/"figure.svg")
    checked,after,_ = svg_source(out/"figure.svg")
    saved_text = list(checked.iter(SVG+"text"))
    for rec in records:
        if "match" in rec:
            el = saved_text[rec["svg_text_index"]]
            check("id" not in el.attrib,"readback_mismatch","Leaked temporary identifier")
        else:
            el = after[rec["id"]]
        check([s.text for s in el] == [row["text"] for row in rec["lines"]],
              "readback_mismatch",rec["id"])
        el.getparent().remove(el)
        rec["text_check"] = "svg_readback"
    check(ET.tostring(clean) == ET.tostring(checked), "structure_changed", "Untargeted markup changed")
    final,_ = render(out/"figure.svg",out/"figure.png",size,folder)
    return original,blank,final,engine

def png_reference(parent, spec, size, mask=False):
    check(isinstance(spec,dict) and set(spec)=={"path","sha256"} and isinstance(spec["path"],str),
          "missing_raster_evidence","Expected independent PNG evidence with path and sha256")
    path = (parent/spec["path"]).resolve()
    check(path.is_file() and re.fullmatch(r"[0-9a-f]{64}",str(spec["sha256"])) and
          digest(path)==spec["sha256"], "raster_evidence_hash","PNG evidence missing or hash mismatch")
    with Image.open(path) as im:
        check(im.format=="PNG" and im.size==size and im.n_frames==1 and
              im.mode in ({"1","L"} if mask else {"RGB","RGBA"}),
              "invalid_raster_evidence","Evidence must be lossless, aligned, and PNG")
        image = im.convert("L") if mask else im.copy()
    if mask:
        check(not any(image.histogram()[1:255]),"invalid_raster_evidence","Mask must be binary")
    return image

def raster(source, records, areas, face, parent, out, plan):
    scoped = "raster_evidence" in plan
    with Image.open(source) as im:
        check(im.format=="PNG" and im.mode in {"RGB","RGBA"} and im.n_frames==1 and
              math.prod(im.size) <= MAX_PIXELS,"unsupported_png","Require single RGB/RGBA PNG")
        original = im.copy()
    blank = original.copy()
    if scoped:
        evidence = plan["raster_evidence"]
        check(isinstance(evidence,dict) and set(evidence)=={"clean_plate","old_glyph_mask"},
              "missing_raster_evidence","Need trusted plate and independent old glyph mask")
        plate = png_reference(parent,evidence["clean_plate"],original.size)
        mask = png_reference(parent,evidence["old_glyph_mask"],original.size,mask=True)
        check(mask.tobytes()==diff(original,plate).tobytes(), "raster_mask_mismatch",
              "Changed pixels must exactly match the independently provided mask")
        check(not outside_pixels(mask,[tuple(r["erase_bounds_xyxy"]) for r in records]),
              "outside_erase","Mask exceeds authorized erase boxes")
        blank.paste(plate.convert(original.mode),(0,0),mask)
    for rec,area in zip(records,areas):
        bg = color(rec["background"])
        region = original.crop(area)
        check(original.mode=="RGB" or region.getchannel("A").getextrema()==(255,255),
              "transparent_background",rec["id"])
        w,h = region.size
        for edge in [(0,0,w,2),(0,h-2,w,h),(0,0,2,h),(w-2,0,w,h)]:
            strip = region.crop(edge).convert("RGB")
            check(solid(strip) and strip.getpixel((0,0))==bg,
                  "unsafe_background", f"{rec['id']}: check the edges and background")
        if scoped:
            clean = plate.crop(area).convert("RGBA")
            check(solid(clean) and clean.getpixel((0,0))==(*bg,255),
                  "unsafe_background",f"{rec['id']}: nonuniform plate in draw box")
            rec["erased_pixel_count"] = mask.crop(tuple(rec["erase_bounds_xyxy"])).histogram()[255]
        else:
            blank.paste(bg if original.mode=="RGB" else (*bg,255),area)
        rec["text_check"] = "provided_source_and_draw_commands_only"
    final = blank.copy()
    draw = ImageDraw.Draw(final)
    for rec in records:
        font = face.font(rec["size"])
        for line in rec["lines"]:
            if isinstance(font, MixedMetrics):
                line["font_runs"] = []
                for dx, run_font, part in font.positioned(line["text"]):
                    check(not ud.combining(part[0]), "unsupported_cluster",
                          "A combining mark needs its base in the same font")
                    role = "primary" if run_font is font.primary else "fallback"
                    line["font_runs"].append({"font":role, "text":part, "dx":dx})
                    draw.text((line["x"]+dx,line["y"]),part,font=run_font,
                              fill=rec["fill"],anchor="ls")
            else:
                draw.text((line["x"],line["y"]),line["text"],font=font,
                          fill=rec["fill"],anchor="ls")
    final.save(out/"figure.png",icc_profile=original.info.get("icc_profile"))
    with Image.open(out/"figure.png") as im:
        return original,blank,im.copy(),"Pillow"

def prepare(plan, size, face, kind):
    areas, records, taken = [], [], set()
    blocked = [box(b,size,"protected") for b in plan.get("protected",[])]
    langs = LANGUAGES.get(plan.get("language"))
    check(langs, "language", "Choose zh, en, bilingual, zh-en or en-zh")
    items = plan["labels"]
    check(isinstance(items,list) and 1 <= len(items) <= 100,"invalid_input","Provide 1..100 labels")
    for index, item in enumerate(items):
        anonymous = kind=="svg" and "id" not in item
        if anonymous:
            check("box" in item and "before" in item,"missing_scope","Need exact before and box")
            ref = f"label[{index}]"
        else:
            name = text(item["id"],"id")
            check(re.fullmatch(r"[\w.:-]+",name) and name not in taken,"duplicate_or_bad_id",name)
            taken.add(name)
            ref = name
        old = text(item["before"], ref+".before")
        bounds = box(item["box"],size,ref)
        check(not any(intersect(bounds,z) for z in areas+blocked),"overlap",ref)
        areas.append(bounds)
        fill = item["fill"]
        color(fill)
        rec = {"before":old, "box":item["box"], "fill":fill, "source_index":index}
        if anonymous:
            rec["match"] = "exact_box"
            if "request_id" in item:
                rec["request_id"] = text(item["request_id"],"request_id")
        else:
            rec["id"] = name
        if kind == "png":
            check(item.get("confirmed_text_only") is True, "unconfirmed_edit",ref)
            rec["background"] = item["background"]
            color(rec["background"])
            if "erase_box" in item or "raster_evidence" in plan:
                check("erase_box" in item and "raster_evidence" in plan,
                      "missing_raster_evidence","Provide erase_box and raster_evidence together")
                erase = box(item["erase_box"],size,ref+".erase_box")
                check(bounds[0]<=erase[0]<erase[2]<=bounds[2] and bounds[1]<=erase[1]<erase[3]<=bounds[3],
                      "outside_erase",ref)
                rec["erase_bounds_xyxy"] = list(erase)
        if "evidence" in item:
            rec["evidence"] = text(item["evidence"], ref+".evidence")
        rec.update(layout(dict(item,id=ref),langs,face,plan["font"],bounds))
        records.append(rec)
    return records,areas

def within(inner, outer):
    return (outer[0] <= inner[0] and outer[1] <= inner[1] and
            inner[2] <= outer[2] and inner[3] <= outer[3])

def bind_case_scope(case, plan, size, source, case_dir):
    """A plan can narrow native pixel permissions, never expand them."""
    if "source_sha256" in case:
        check(digest(source)==case["source_sha256"], "source_hash",
              "Source differs from the original case hash")
    items = case.get("labels")
    native = (isinstance(items,list) and bool(items) and
              all(isinstance(r,dict) and isinstance(r.get("box"),list) and
                  len(r["box"])==4 and "before" in r for r in items))
    protected = case.get("protected", [])
    if native or (isinstance(protected,list) and all(isinstance(b,list) and len(b)==4
                     and all(type(n) is int for n in b) for b in protected)):
        check(isinstance(protected,list) and isinstance(plan.get("protected",[]),list),
              "bad_box","Expected a list of protected areas")
        # prepare() validates every inherited rectangle, including malformed ones.
        plan["protected"] = protected + plan.get("protected", [])
    if not native:
        return
    if isinstance(case.get("source"),str):
        original_path = (case_dir / case["source"]).resolve()
        check(source == original_path or (original_path.is_file() and
              original_path.stat().st_size==source.stat().st_size and
              digest(original_path)==digest(source)), "plan_conflict",
              "Mapped source differs from original case")
    # Check spatial permissions even for multiple versions or anonymous SVGs.
    bounds = [box(r["box"],size,"case.box") for r in items]
    lang = case.get("language")
    single = (isinstance(lang,str) and lang in LANGUAGES and
              not any(k in case for k in ("versions","languages","variants","outputs"))
              and all(set(LANGUAGES[lang]) <= r.keys() for r in items))
    if single:
        check(LANGUAGES.get(plan.get("language")) == LANGUAGES[lang],
              "plan_conflict","Language or order differs from original case")
        check(len(plan["labels"])==len(items),"plan_conflict","Target count differs")
    if "raster_evidence" in case:
        for key in ("old_glyph_mask","clean_plate"):
            ref = case["raster_evidence"][key]
            check(plan.get("raster_evidence",{}).get(key,{}).get("sha256")==ref["sha256"],
                  "plan_conflict", f"{key} hash differs from original case")
    used = set()
    for row in plan["labels"]:
        b = box(row["box"],size,"plan.box")
        hits = [i for i,r in enumerate(items) if within(b,bounds[i]) and
                ("id" not in r or r["id"]==row.get("id")) and r["before"]==row.get("before")]
        check(len(hits)==1 and hits[0] not in used,"plan_conflict",
              "Each target must match one original ID/text and stay inside its authorized box")
        used.add(hits[0])
        original = items[hits[0]]
        if "erase_box" in original:
            check(row.get("erase_box")==original["erase_box"],"plan_conflict",
                  "Erase permission differs from original case")
        if original.get("confirmed_text_only") is False:
            check(row.get("confirmed_text_only") is not True,"plan_conflict",
                  "Original case did not confirm a text-only area")
        if single:
            for field in LANGUAGES[lang]:
                check(row.get(field)==original[field], "plan_conflict",
                      f"Original label {hits[0]} differs in {field}")

def check_contract(contract, result):
    """Validate only explicit JSON types, required names, properties and array items.
    Never resolve a reference or read paths supplied by a schema.
    """
    if isinstance(contract,list):
        contract = {"required":contract}
    missing, issues = [], []
    absent = object()
    def visit(spec, value, path):
        if not isinstance(spec,dict) or set(spec)-{"type","required","properties","items"}:
            issues.append(f"{path}: unsupported schema")
            return
        kind = spec.get("type")
        req, props = spec.get("required",[]), spec.get("properties",{})
        if (not isinstance(req,list) or not all(isinstance(k,str) for k in req)
                or len(set(req))!=len(req) or not isinstance(props,dict)):
            issues.append(f"{path}: invalid schema")
            return
        if "type" in spec:
            types = {"object":dict, "array":list, "string":str, "boolean":bool,
                     "integer":int, "number":(int,float), "null":type(None)}
            if not isinstance(kind,str) or kind not in types:
                issues.append(f"{path}: unsupported type")
                return
            if value is not absent and (not isinstance(value,types[kind]) or
                    (kind in ("integer","number") and type(value) is bool)):
                issues.append(f"{path}: type mismatch")
                return
        if isinstance(value,dict):
            for key in req:
                if key not in value:
                    missing.append(key if path=="$" else f"{path}.{key}")
        for key,sub in props.items():
            child = value.get(key,absent) if isinstance(value,dict) else absent
            visit(sub,child,f"{path}.{key}")
        if "items" in spec:
            if isinstance(value,list) and value:
                for idx,item in enumerate(value):
                    visit(spec["items"],item,f"{path}[{idx}]")
            else:
                visit(spec["items"],absent,f"{path}[]")
    if not isinstance(contract,dict) or not ({"required","properties"} & contract.keys()):
        issues.append("Unrecognized output contract")
    else:
        visit(contract,result,"$")
    return {"scope":"required, type, properties, items", "missing":sorted(missing),
            "issues":issues}

def build(args, case, folder, stage, result):
    name = case["case_id"]
    check((isinstance(name,str) and name.strip()) or type(name) is int, "case_id","Missing case_id")
    plan = load(args.plan) if args.plan else case
    plan_id = plan.get("case_id")
    check(type(plan_id) is type(name) and plan_id == name, "case_id","Incorrect plan case_id")
    parent = (args.plan or args.case).resolve().parent
    source = (parent / plan["source"]).resolve()
    check(source.is_file(), "missing_source",str(source))
    task = args.task or args.case.parent/"task.md"
    check(task.is_file() and task.read_text(encoding="utf-8-sig").strip(), "missing_task","Missing task.md")
    items = {"case":args.case,"task":task,"original":source}
    if args.plan:
        items["plan"] = args.plan
    result["sources"] = {k:{"name":p.name,"sha256":digest(p)} for k,p in items.items()}
    if "source_sha256" in plan:
        check(plan["source_sha256"] == result["sources"]["original"]["sha256"],
              "source_hash","The source differs from the confirmed drawing")
    kind = source.suffix.lower().lstrip(".")
    check(kind in {"svg","png"},"unsupported_source","Supply a static SVG or PNG")
    if kind=="svg":
        data = svg_source(source)
        size = data[2]
    else:
        with Image.open(source) as im:
            size = im.size
    if args.plan:
        bind_case_scope(case,plan,size,source,args.case.resolve().parent)
    if args.anonymous_svg:
        check(kind=="svg" and not any("id" in el.attrib for el in data[0].iter(SVG+"text")),
              "id_required","--anonymous-svg requires all SVG text nodes to lack IDs")
        plan = copy.deepcopy(plan)
        seen = set()
        for item in plan["labels"]:
            if "id" in item:
                key = text(item.pop("id"),"id")
                check(key not in seen and key not in data[1] and re.fullmatch(r"[\w.:-]+",key),
                      "duplicate_or_bad_id",key)
                seen.add(key)
                item["request_id"] = key
    face = Face(plan["font"])
    records,areas = prepare(plan,size,face,kind)
    if args.translated_svg:
        check(kind=="svg","unsupported_source","--translated-svg is for SVG only")
        for rec in records:
            rec["allow_translation"]=True
    if kind=="svg":
        original,blank,final,engine = vector(source,data,records,areas,face,folder,stage)
    else:
        original,blank,final,engine = raster(source,records,areas,face,parent,stage,plan)
        if "raster_evidence" in plan:
            result["sources"]["raster_evidence"] = plan["raster_evidence"]
        result["uncertainty"].append("PNG original text and empty backgrounds depend on supplied review; no OCR.")
    old_mask, ink_mask = diff(original,blank), diff(final,blank)
    counts = [outside_pixels(mask,areas) for mask in (old_mask,ink_mask,diff(original,final))]
    check(not any(counts), "outside_changes", f"Outside old/new/difference pixels: {counts}")
    warnings = []
    for rec,bounds in zip(records,areas):
        inspect_ink(rec,bounds,old_mask,ink_mask,blank,final)
        if rec.get("peak_contrast",0) < 3:
            warnings.append(f"{rec['id']}: low or unmeasurable contrast. Inspect against intended background.")
    result["uncertainty"].extend(warnings)
    check(digest(source)==result["sources"]["original"]["sha256"],"source_hash","Source changed during rendering")
    write_json(stage/"labels.json",records)
    result.update({"status":"partial" if warnings else "ok","language":plan["language"],"canvas_px":list(size),
                   "artifacts":{p.name:digest(p) for p in sorted(stage.iterdir())},
                   "label_checks":records,"renderer":engine,"font":face.meta,
                   "checks":{"outside_changed_pixels":counts[-1],"old_ink_outside":counts[0],
                             "new_ink_outside":counts[1],"non_target_svg":True if kind=="svg" else None}})
    report = check_contract(case.get("output_contract"),result)
    result["contract_check"] = report
    if report["missing"] or report["issues"]:
        result["status"] = "partial"
        result["uncertainty"].append("Review missing fields and schema issues in contract_check.")
    return 0 if result["status"] == "ok" else 3

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--plan",type=Path,help="Explicit normalized plan prepared from actual case inputs")
    p.add_argument("--task",type=Path,help="Override task.md next to case")
    p.add_argument("--translated-svg",action="store_true",help="Opt in to measured translate(x,y) on text/groups; requires Inkscape")
    p.add_argument("--anonymous-svg",action="store_true",
                   help="Only for SVG with no text IDs: treat supplied IDs as request keys")
    args = p.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True,exist_ok=True)
    reserved = ["figure.png","figure.svg","labels.json","result.json"]
    if any(os.path.lexists(args.out/name) for name in reserved):
        print("Output exists, use a fresh folder. No files overwritten.",file=sys.stderr)
        return 2
    result = {"case_id":None,"version":VERSION,"status":"error","uncertainty":[]}
    with tempfile.TemporaryDirectory(prefix=".label-proof-",dir=args.out) as tmp:
        folder = Path(tmp)
        stage = folder/"outputs"
        stage.mkdir()
        try:
            case = load(args.case)
            result["case_id"] = case.get("case_id")
            code = build(args,case,folder,stage,result)
        except Exception as exc:
            code = 2
            result = {"case_id":result.get("case_id"),"version":VERSION,"status":"error",
                      "error":{"code":getattr(exc,"code",type(exc).__name__), "message":str(exc)},
                      "sources":result.get("sources",{}), "uncertainty":["No verified artifact released."]}
        if code != 2:
            for path in stage.iterdir():
                path.replace(args.out/path.name)
        write_json(folder/"result.json",result)
        (folder/"result.json").replace(args.out/"result.json")
    print(json.dumps({k:v for k,v in result.items() if k in ("case_id","status","error")},ensure_ascii=False))
    return code

if __name__ == "__main__":
    raise SystemExit(main())
