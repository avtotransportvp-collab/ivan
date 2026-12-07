import ast
import pathlib
import unittest

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "jarvis_warranty.py"


class SafetyAndParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.text, filename=str(SOURCE))
        cls.app = next(n for n in cls.tree.body if isinstance(n, ast.ClassDef) and n.name == "JarvisWarrantyApp")
        cls.methods = {n.name: n for n in cls.app.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def calls(self, method, attr):
        return [
            n for n in ast.walk(self.methods[method])
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr
        ]

    def test_source_compiles(self):
        compile(self.tree, str(SOURCE), "exec")

    def test_max_send_requires_explicit_confirmation(self):
        self.assertTrue(self.calls("send_to_max", "askyesno"))

    def test_auto_cycle_never_sends_without_approval(self):
        self.assertFalse(self.calls("_scan_worker", "_run_send_to_max"))

    def test_worker_does_not_read_tk_credentials(self):
        worker = ast.get_source_segment(self.text, self.methods["_scan_worker"])
        self.assertNotIn("login_entry.get", worker)
        self.assertNotIn("pass_entry.get", worker)
        self.assertNotIn("keep_giga_var.get", worker)

    def test_unknown_dsk_end_date_is_not_treated_as_active(self):
        self.assertIn("end_date_obj is not None", self.text)
        self.assertNotIn("end_date_obj is None) or (end_date_obj >= today)", self.text)

    def test_password_is_dpapi_protected(self):
        self.assertIn("CryptProtectData", self.text)
        self.assertIn("dpapi:v1:", self.text)
        self.assertNotIn('f"ITSNN_PASSWORD={password.strip()}', self.text)

    def test_max_sender_does_not_use_screen_coordinates(self):
        sender = ast.get_source_segment(self.text, self.methods["_run_send_to_max"])
        self.assertNotIn("pyautogui.click", sender)


if __name__ == "__main__":
    unittest.main()
