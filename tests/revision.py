"""Small CLI regressions. Use an installed Noto Sans CJK SC family."""
from pathlib import Path
import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1]

class Revision(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.source = self.dir/"source.png"
        self.original = Image.new("RGB", (430,152), "white")
        draw = ImageDraw.Draw(self.original)
        draw.text((46,40), "pH", fill="black")
        draw.line((360,12,360,120), fill="blue")
        self.original.save(self.source)
        (self.dir/"task.md").write_text("Use the original case text and preserve the blue line.")
        self.case = {
            "case_id":"revision", "language":"en", "source":"source.png",
            "font":{"family":"Noto Sans CJK SC","min_size":20,"max_size":20},
            "protected":[[360,12,23,110]],
            "labels":[{"id":"T", "box":[28,13,325,109], "before":"pH", "en":"pH 12",
                       "padding":4, "fill":"#121212","background":"#ffffff","confirmed_text_only":True}],
            "output_contract":{"required":["case_id","status","artifacts","label_checks"]}}

    def invoke(self, code=0, plan=None):
        case = self.dir/"case.json"
        case.write_text(json.dumps(self.case))
        out = Path(tempfile.mkdtemp(dir=self.dir))
        args = [sys.executable,"-B",str(ROOT/"scripts/labelproof.py"),str(case),str(out)]
        if plan is not None:
            path = self.dir/"plan.json"
            path.write_text(json.dumps(plan))
            args.extend(["--plan",str(path)])
        p = subprocess.run(args,capture_output=True,text=True,timeout=40)
        self.assertEqual(p.returncode,code,p.stdout+p.stderr)
        result = json.loads((out/"result.json").read_text())
        self.assertEqual(result["status"],{0:"ok",2:"error",3:"partial"}[code])
        if code==2:
            self.assertEqual([f.name for f in out.iterdir()],["result.json"])
            return result["error"]["code"]
        with Image.open(out/"figure.png") as image:
            delta = ImageChops.difference(image.convert("RGB"),self.original)
            self.assertIsNone(delta.crop((360,12,383,122)).getbbox())
            x,y,w,h = self.case["labels"][0]["box"]
            delta.paste((0,0,0),(x,y,x+w,y+h))
            self.assertIsNone(delta.getbbox())
        labels=json.loads((out/"labels.json").read_text())
        self.assertEqual(labels,result["label_checks"])
        self.assertEqual("".join(t["text"] for t in labels[0]["lines"]),self.case["labels"][0]["en"])
        self.assertEqual(labels[0]["size"],20)
        return result

    def test_words_after_numbers(self):
        for text,width,expected in [("pH = 7.4 buffer",100,["pH = 7.4 ","buffer"]),
                                    ("Phase 1 calibration",120,["Phase 1 ","calibration"])]:
            self.case["labels"][0].update(en=text,box=[28,13,width,109])
            self.assertEqual([r["text"] for r in self.invoke()["label_checks"][0]["lines"]],expected)

    def test_units_stay_together(self):
        for text,width in [("12 μm",57),("(2.0 ± 0.1) ms",118)]:
            self.case["labels"][0].update(en=text,box=[28,13,width,109])
            self.assertEqual(self.invoke(2),"no_fit")

    def test_original_box_and_protected(self):
        plan = copy.deepcopy(self.case)
        plan.pop("protected")
        plan["labels"][0]["box"]=[28,6,350,126]
        self.assertEqual(self.invoke(2,plan),"plan_conflict")
        plan["labels"][0]["box"]=[34,16,190,97]
        self.invoke(0,plan)
        self.case["protected"].append([200,20,10,10])
        self.assertEqual(self.invoke(2,plan),"overlap")
        self.case["protected"]=[[100,20,"10",12]]
        self.assertEqual(self.invoke(2,plan),"bad_box")

    def test_original_hash_and_content(self):
        plan = copy.deepcopy(self.case)
        self.case["source_sha256"]="0"*64
        self.assertEqual(self.invoke(2,plan),"source_hash")
        self.case["source_sha256"]=hashlib.sha256(self.source.read_bytes()).hexdigest()
        plan["labels"][0]["en"]="pH 13"
        self.assertEqual(self.invoke(2,plan),"plan_conflict")

    def test_contract(self):
        contract=self.case["output_contract"]
        items={"type":"object","required":["size"],"properties":{"size":{"type":"integer"}}}
        contract.update(type="object",properties={"label_checks":{"type":"array","items":items}})
        self.invoke()
        items["properties"]["size"]["type"]="string"
        self.assertTrue(self.invoke(3)["contract_check"]["issues"])
        items["properties"]["size"]["type"]="integer"
        items["required"].append("extra")
        self.assertEqual(self.invoke(3)["contract_check"]["missing"],["$.label_checks[0].extra"])
        items["required"].pop()
        contract["properties"]["optional"]={"$ref":"unresolved"}
        self.assertTrue(self.invoke(3)["contract_check"]["issues"])

if __name__ == "__main__":
    unittest.main(verbosity=2)

