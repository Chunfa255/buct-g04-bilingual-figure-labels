"""Check transform handling via the real CLI with an independent XML and pixel comparison."""
import unittest, subprocess, shutil
import anonymous as fixture
from xml.etree import ElementTree as ET
from PIL import Image, ImageChops
class Shift(unittest.TestCase):
    def run_cli(self,error=None):
        import json,sys
        self.source.write_text(self.svg)
        plan=self.folder/"case.json"
        plan.write_text(json.dumps(self.spec))
        out=self.folder/"out"
        r=subprocess.run([sys.executable,str(fixture.ROOT/"scripts/labelproof.py"),str(plan),str(out),"--translated-svg"],capture_output=True,text=True,timeout=60)
        self.assertEqual(r.returncode,2 if error else 0,r.stdout+r.stderr)
        data=json.loads((out/"result.json").read_text())
        if error:
            self.assertEqual(data["error"]["code"],error)
            self.assertEqual([x.name for x in out.iterdir()],["result.json"])
        return out,data
    def setUp(self):
        fixture.AnonymousTests.setUp(self)
        self.svg=self.svg.replace('<g font-family','<g transform="translate(15,-2)" font-family').replace('<text x="300" y="45"', '<text transform="translate(-10 3)" x="300" y="45"')
    def verify(self):
        out,data=self.run_cli()
        self.assertEqual(data["checks"]["outside_changed_pixels"],0)
        self.assertEqual(data["label_checks"][0]["translation_xy"],[5,1])
        nodes=ET.parse(out/"figure.svg").findall(".//{*}text")
        self.assertEqual(["".join(n.itertext()) for n in nodes],["Offset","Measured offset","Offset-High"])
        self.assertEqual(nodes[1].get("transform"),"translate(-10 3)")
        pictures=[]
        for i,svg in enumerate((self.source,out/"figure.svg")):
            png=self.folder/f"{i}.png"
            subprocess.run(["inkscape",str(svg),"-o",str(png)],check=True,capture_output=True)
            pictures.append(Image.open(png).convert("RGB"))
        delta=ImageChops.difference(*pictures)
        self.assertTrue(delta.crop((280,16,465,60)).getbbox())
        delta.paste(0,(280,16,465,60))
        self.assertFalse(delta.getbbox())
    def test_nested(self):
        self.verify()
    def test_named(self):
        self.svg=self.svg.replace('<text transform','<text id="right" transform')
        self.target["id"]="right"
        self.verify()
    def test_outside(self):
        self.svg=self.svg.replace('translate(-10 3)','translate(-190 3)')
        self.run_cli("outside_target")
    def test_ambiguous(self):
        self.svg=self.svg.replace('x="30"','x="310"')
        self.run_cli("ambiguous_target")
    def test_rotate(self):
        self.svg=self.svg.replace('translate(-10 3)','rotate(1)')
        self.run_cli("unverified_position")
    def test_scale(self):
        self.svg=self.svg.replace('translate(15,-2)','scale(1.2)')
        self.run_cli("unverified_position")
if __name__=="__main__":unittest.main()
