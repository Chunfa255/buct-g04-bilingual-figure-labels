#!/usr/bin/env python3
"""Black-box checks. This program does not import the implementation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import os
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as XML

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT/"examples"
SVG = "{http://www.w3.org/2000/svg}"
LANG = "{http://www.w3.org/XML/1998/namespace}lang"

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def rasterize(source, png):
    env = dict(os.environ, INKSCAPE_PROFILE_DIR=str(png.parent/"test-profile"),
               XDG_CACHE_HOME=str(png.parent/"cache"))
    if shutil.which("inkscape"):
        command = ["inkscape", str(source), "-o", str(png)]
    else:
        command = ["rsvg-convert", "-o", str(png), str(source)]
    subprocess.run(command,check=True,capture_output=True,env=env,timeout=45)

def unedited_xml(path, ids):
    root = XML.parse(path).getroot()
    for parent in root.iter():
        for el in list(parent):
            if el.get("id") in ids:
                parent.remove(el)
    return XML.tostring(root)

class TestLabelProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.original = cls.base/"source.png"
        rasterize(EX/"bench.svg",cls.original)
    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()
    def setUp(self):
        self.folder = self.base/self._testMethodName
        self.folder.mkdir()
        self.data = read(EX/"case.json")
        self.data["source"] = str(EX/"bench.svg")
        self.targets = self.data["labels"]
        self.out = self.folder/"result"
        self.case = self.folder/"case.json"
        shutil.copyfile(EX/"task.md",self.folder/"task.md")
    def invoke(self, expected=0, extra=()):
        self.case.write_text(json.dumps(self.data,ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run([sys.executable,str(ROOT/"scripts/labelproof.py"),str(self.case),
                               str(self.out), *extra],cwd=self.folder,timeout=100,capture_output=True,text=True)
        self.assertEqual(proc.returncode,expected,proc.stdout+proc.stderr)
        result = read(self.out/"result.json")
        self.assertEqual(result["case_id"],self.data["case_id"])
        return result
    def rejected(self, code):
        result = self.invoke(2)
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["error"]["code"],code,result)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),["result.json"])
    def pixels(self):
        with Image.open(self.original) as ref, Image.open(self.out/"figure.png") as new:
            self.assertEqual(new.size, (1260,570))
            self.assertEqual(new.format, "PNG")
            delta = ImageChops.difference(ref.convert("RGBA"), new.convert("RGBA"))
            for label in self.targets:
                x,y,w,h = label["box"]
                region = (x,y,x+w,y+h)
                rgb = new.crop(region).convert("RGB")
                ink = ImageChops.difference(rgb, Image.new("RGB",rgb.size,"white")).getbbox()
                self.assertIsNotNone(ink)
                self.assertGreater(min(ink[0],ink[1],w-ink[2],h-ink[3]),0)
                self.assertIsNotNone(delta.crop(region).convert("RGB").getbbox())
                delta.paste((0,0,0,0),region)
            self.assertTrue(all(c.getbbox() is None for c in delta.split()),"Unexpected changed pixels")
    def verify_svg(self, order, result):
        original = EX/"bench.svg"
        svg = self.out/"figure.svg"
        tree = XML.parse(svg).getroot()
        names = {x["id"] for x in self.targets}
        self.assertEqual(unedited_xml(original,names),unedited_xml(svg,names))
        self.assertEqual(result["sources"]["original"]["sha256"],checksum(original))
        self.assertEqual(set(result["artifacts"]),{"figure.svg","figure.png","labels.json"})
        for name, value in result["artifacts"].items():
            self.assertEqual(checksum(self.out/name),value)
        self.assertEqual(read(self.out/"labels.json"),result["label_checks"])
        for spec in self.targets:
            nodes = tree.findall(f".//{SVG}text[@id='{spec['id']}']")
            self.assertEqual(len(nodes),1)
            node = nodes[0]
            self.assertEqual(node.get("fill"),spec["fill"])
            self.assertEqual(node.get("font-family"),self.data["font"]["family"])
            self.assertGreaterEqual(int(node.get("font-size")),self.data["font"]["min_size"])
            self.assertEqual(list(dict.fromkeys(t.get(LANG) for t in node)),order)
            for lang in order:
                self.assertEqual("".join(t.text for t in node if t.get(LANG)==lang),spec[lang])
            self.assertEqual("".join(node.itertext()),"".join(spec[lang] for lang in order))
        self.pixels()
        rasterize(svg,self.folder/"repeat.png")
        with Image.open(self.folder/"repeat.png") as im, Image.open(self.out/"figure.png") as new:
            self.assertEqual(im.convert("RGBA").tobytes(),new.convert("RGBA").tobytes())
    def test_bilingual_exact_symbols_and_layout(self):
        result = self.invoke()
        self.assertEqual(result["status"],"ok")
        self.verify_svg(["zh","en"],result)
        spans = XML.parse(self.out/"figure.svg").findall(f".//{SVG}text[@id='delay']/{SVG}tspan")
        self.assertEqual(sum("(2.0 ± 0.1) ms" in t.text for t in spans),2)
        self.assertGreater(len(spans),2)
    def test_english_in_chinese_task(self):
        self.data["language"]="en"
        del self.targets[0]["zh"]
        self.targets[0]["en"]="Drift −2.5 µm"
        self.verify_svg(["en"],self.invoke())
    def test_chinese(self):
        self.data["language"]="zh"
        self.verify_svg(["zh"],self.invoke())
    def test_reverse_order(self):
        self.data["language"]="en-zh"
        self.verify_svg(["en","zh"],self.invoke())
    def test_swapped_regions(self):
        a,b=self.targets[:2]
        a["box"],b["box"]=b["box"],a["box"]
        self.rejected("source_position")
    def test_stale_drawing(self):
        self.data["source_sha256"]="a"*64
        self.rejected("source_hash")
    def test_graphic_inside_label(self):
        # A separator inside the edit area must survive, even if protected[] is incomplete.
        self.targets[0]["box"]=[61,265,328,166]
        self.rejected("busy_background")
    def test_low_contrast(self):
        self.targets[0]["fill"]="#f5f5f5"
        result=self.invoke(3)
        self.assertEqual(result["status"],"partial")
        self.assertLess(result["label_checks"][0]["peak_contrast"],3)
        self.assertTrue(any("contrast" in row for row in result["uncertainty"]))
    def test_unrendered_ink(self):
        self.targets[0]["fill"]="#FFFFFF"
        self.rejected("no_ink")
    def test_incorrect_png_background(self):
        self.data["source"]=str(self.original)
        for t in self.targets:
            t.update(confirmed_text_only=True,background="#121212")
        self.rejected("unsafe_background")
    def test_wrong_original(self):
        self.targets[0]["before"]="Ofset 8 um"
        self.rejected("source_mismatch")
    def test_overlapping_targets(self):
        self.targets[1]["box"]=[380,300,300,130]
        self.rejected("overlap")
    def test_protected_overlap(self):
        self.data["protected"]=[[66,318,12,12]]
        self.rejected("overlap")
    def test_long_unbreakable(self):
        self.targets[1]["en"]="W"*140
        self.rejected("no_fit")
    def test_font_substitution(self):
        self.data["font"]["family"]="NoSuchTypeface993"
        self.rejected("font_missing")
    def test_missing_glyph(self):
        self.targets[0]["zh"]="横向偏移 🦄"
        self.rejected("missing_glyph")
    def test_duplicate_id(self):
        self.targets[1]["id"]=self.targets[0]["id"]
        self.rejected("duplicate_or_bad_id")
    def test_outside_box(self):
        self.targets[0]["box"]=[1100,287,330,100]
        self.rejected("bad_box")
    def test_invalid_language(self):
        self.data["language"]="auto"
        self.rejected("language")
    def test_unknown_contract(self):
        self.data["output_contract"]["required"].append("new_case_field")
        result = self.invoke(3)
        self.assertEqual(result["status"],"partial")
        self.assertNotIn("new_case_field", result)
        self.assertEqual(result["contract_check"]["missing"],["new_case_field"])
    def test_png(self):
        self.data["source"]=str(self.original)
        for t in self.targets:
            t.update(confirmed_text_only=True,background="#FFFFFF")
        result = self.invoke()
        self.assertTrue(any("no OCR" in x for x in result["uncertainty"]))
        self.assertFalse((self.out/"figure.svg").exists())
        self.pixels()
    def test_unconfirmed_png(self):
        self.data["source"]=str(self.original)
        self.rejected("unconfirmed_edit")
    def test_no_overwrite(self):
        self.invoke()
        snapshots = {p.name:checksum(p) for p in self.out.iterdir()}
        self.data["language"]="zh"
        self.invoke(2)
        self.assertEqual(snapshots,{p.name:checksum(p) for p in self.out.iterdir()})
    def test_normalized_plan(self):
        plan = self.folder/"normalized.json"
        plan.write_text(json.dumps(self.data))
        self.data.pop("labels")
        self.data.pop("language")
        result = self.invoke(extra=("--plan",str(plan)))
        self.assertEqual(result["sources"]["plan"]["sha256"],checksum(plan))
        self.verify_svg(["zh","en"],result)
    def test_plan_case_id_bool_type_mismatch(self):
        self.data["case_id"] = 1
        plan_data = dict(self.data, case_id=True)
        plan = self.folder/"normalized.json"
        plan.write_text(json.dumps(plan_data))
        result = self.invoke(2, extra=("--plan",str(plan)))
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["error"]["code"],"case_id")
        self.assertIs(type(result["case_id"]),int)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),["result.json"])
    def test_plan_case_id_zero_vs_false_type_mismatch(self):
        self.data["case_id"] = 0
        plan_data = dict(self.data, case_id=False)
        plan = self.folder/"normalized.json"
        plan.write_text(json.dumps(plan_data))
        result = self.invoke(2, extra=("--plan",str(plan)))
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["error"]["code"],"case_id")
        self.assertIs(type(result["case_id"]),int)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),["result.json"])
    def test_plan_case_id_float_type_mismatch(self):
        self.data["case_id"] = 1
        plan_data = dict(self.data, case_id=1.0)
        plan = self.folder/"normalized.json"
        plan.write_text(json.dumps(plan_data))
        result = self.invoke(2, extra=("--plan",str(plan)))
        self.assertEqual(result["status"],"error")
        self.assertEqual(result["error"]["code"],"case_id")
        self.assertIs(type(result["case_id"]),int)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),["result.json"])
    def test_plan_case_id_int_match(self):
        self.data["case_id"] = 1
        plan = self.folder/"normalized.json"
        plan.write_text(json.dumps(self.data))
        self.data.pop("labels")
        self.data.pop("language")
        result = self.invoke(extra=("--plan",str(plan)))
        self.assertIs(type(result["case_id"]),int)
        self.assertEqual(result["case_id"],1)
        self.verify_svg(["zh","en"],result)

if __name__=="__main__":
    unittest.main(verbosity=2)
