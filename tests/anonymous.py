"""Black-box tests for exact spatial selection. No candidate imports."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
DRAWING="""<svg xmlns="http://www.w3.org/2000/svg" width="500" height="180" viewBox="0 0 500 180">
<rect width="500" height="180" fill="white"/>
<g font-family="Noto Sans CJK SC" font-size="16">
<text x="30" y="45">Offset</text>
<text x="300" y="45">Offset</text>
<text x="300" y="110">Offset-High</text>
</g>
</svg>"""

class AnonymousTests(unittest.TestCase):
    def setUp(self):
        self.sandbox=tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        self.folder=Path(self.sandbox.name)
        self.source=self.folder/"original.svg"
        self.svg=DRAWING
        self.target={"box":[280,16,185,44],"before":"Offset","en":"Measured offset","fill":"#111111"}
        self.spec={"case_id":"scope","source":self.source.name,"language":"en","labels":[self.target],
                   "font":{"family":"Noto Sans CJK SC","min_size":12,"max_size":16},
                   "output_contract":["case_id","status","label_checks","artifacts"]}
        (self.folder/"task.md").write_text("Replace the exact Offset in the authorized box only.")
    def run_cli(self, error=None, flag=False, suffix="out"):
        self.source.write_text(self.svg,encoding="utf-8")
        before=hashlib.sha256(self.source.read_bytes()).hexdigest()
        plan=self.folder/"case.json"
        plan.write_text(json.dumps(self.spec),encoding="utf-8")
        out=self.folder/suffix
        args=[sys.executable,str(ROOT/"scripts/labelproof.py"),str(plan),str(out)]
        if flag:
            args.append("--anonymous-svg")
        r=subprocess.run(args,capture_output=True,text=True,timeout=70,cwd=self.folder)
        self.assertEqual(r.returncode,2 if error else 0,r.stderr+r.stdout)
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),before)
        data=json.loads((out/"result.json").read_text())
        if error:
            self.assertEqual(data["error"]["code"],error,data)
            self.assertEqual([p.name for p in out.iterdir()],["result.json"])
        else:
            self.assertEqual(data["status"],"ok")
            self.assertEqual(data["sources"]["original"]["sha256"],before)
            self.assertFalse(any(p.name.startswith(".label-proof") for p in out.iterdir()))
        return out,data
    def test_same_word_only_inside_one_box(self):
        out,data=self.run_cli()
        nodes=ET.parse(out/"figure.svg").findall(".//{*}text")
        self.assertEqual(["".join(n.itertext()) for n in nodes],["Offset","Measured offset","Offset-High"])
        self.assertTrue(all(n.get("id") is None for n in nodes))
        check=data["label_checks"][0]
        self.assertEqual((check["exact_candidates"],check["matches_in_box"],check["svg_text_index"]),(2,1,1))
        again,next_data=self.run_cli(suffix="repeat")
        self.assertEqual(next_data["label_checks"],data["label_checks"])
        self.assertEqual((again/"figure.svg").read_bytes(),(out/"figure.svg").read_bytes())
    def test_ambiguous(self):
        self.target["box"]=[8,10,465,59]
        self.run_cli("ambiguous_target")
    def test_substring_is_not_a_match(self):
        self.target["before"]="Off"
        self.run_cli("no_exact_text")
    def test_prefix_elsewhere(self):
        self.target["box"]=[280,80,180,49]
        self.run_cli("outside_target")
    def test_partial_crossing(self):
        self.target["box"]=[319,10,155,55]
        self.run_cli("partial_target")
    def test_transform(self):
        self.svg=DRAWING.replace('<g font-family','<g transform="translate(2 0)" font-family')
        self.run_cli("unverified_position")
    def test_missing_coordinate(self):
        self.svg=DRAWING.replace('x="300" y="45"','y="45"')
        self.run_cli("unverified_position")
    def test_legacy_missing_id_is_strict(self):
        self.target["id"]="not-there"
        self.run_cli("missing_target")
    def test_flag_on_existing_id(self):
        self.target["id"]="not-there"
        self.svg=DRAWING.replace('<text x="30"', '<text id="left" x="30"')
        self.run_cli("id_required",flag=True)
    def test_original_id_required(self):
        self.svg=DRAWING.replace('<text x="300" y="45"','<text id="right" x="300" y="45"')
        self.run_cli("id_required")
    def test_protected_region(self):
        self.spec["protected"]=[[302,14,88,15]]
        self.run_cli("overlap")
    def test_probe_id_collision(self):
        self.svg=DRAWING.replace('<rect width','<rect id="lp-tmp-1" width')
        out,data=self.run_cli()
        self.assertNotEqual(data['label_checks'][0]['id'],"lp-tmp-1")
        self.assertEqual(ET.parse(out/"figure.svg").find(".//{*}rect").get("id"),"lp-tmp-1")
    def test_mixed_strict_and_anonymous(self):
        self.svg=DRAWING.replace('<text x="30"','<text id="left" x="30"')
        self.spec["labels"].append(dict(self.target,id="left",box=[10,16,188,44],en="Left offset"))
        out,_=self.run_cli()
        nodes=ET.parse(out/"figure.svg").findall(".//{*}text")
        self.assertEqual([n.get("id") for n in nodes],["left",None,None])
        self.assertEqual(["".join(n.itertext()) for n in nodes],["Left offset","Measured offset","Offset-High"])
    def test_mixed_native_request_id_no_collision(self):
        self.svg=DRAWING.replace('<text x="30"','<text id="request-0" x="30"')
        self.spec["labels"].append(dict(self.target,id="request-0",box=[10,16,188,44],en="Left offset"))
        out,_=self.run_cli()
        nodes=ET.parse(out/"figure.svg").findall(".//{*}text")
        self.assertEqual([n.get("id") for n in nodes],["request-0",None,None])
        self.assertEqual(["".join(n.itertext()) for n in nodes],["Left offset","Measured offset","Offset-High"])
        self.svg=DRAWING.replace('<text x="30"','<text id="request-1" x="30"')
        self.spec["labels"]=[dict(self.target,id="request-1",box=[10,16,188,44],en="Left offset"),self.target]
        out_rev,_=self.run_cli(suffix="reverse")
        nodes_rev=ET.parse(out_rev/"figure.svg").findall(".//{*}text")
        self.assertEqual([n.get("id") for n in nodes_rev],["request-1",None,None])
        self.assertEqual(["".join(n.itertext()) for n in nodes_rev],["Left offset","Measured offset","Offset-High"])
    def test_mixed_true_duplicate_request_id_rejected(self):
        self.svg=DRAWING.replace('<text x="30"','<text id="request-0" x="30"')
        self.spec["labels"].extend([
            dict(self.target,id="request-0",box=[10,16,188,44],en="Left offset"),
            dict(self.target,id="request-0",box=[10,80,188,44],en="Duplicate offset"),
        ])
        self.run_cli("duplicate_or_bad_id")
    def test_missing_scope(self):
        self.target.pop("box")
        self.run_cli("missing_scope")

if __name__=="__main__":
    unittest.main(verbosity=2)
