"""The payload lint for generated tests (rules/lint.py)."""

from __future__ import annotations

import pytest

OWN = {"app"}


def test_clean_pytest_passes(lint_mod):
    code = ("import pytest\nfrom decimal import Decimal\nfrom unittest.mock import patch\n"
            "from app.pricing import total\n\n\ndef test_total():\n    assert total(Decimal('2')) == 4\n")
    assert lint_mod.lint_test(code, "python", OWN, "pytest", "total") == []


@pytest.mark.parametrize("code,problem", [
    ("import requests\nfrom app import total\ndef test_t():\n    assert total(1)\n", "network"),
    ("import socket\nfrom app import total\ndef test_t():\n    assert total(1)\n", "socket"),
    ("import os\nfrom app import total\ndef test_t():\n    os.system('ls')\n    assert total(1)\n", "shell"),
    ("from app import total\ndef test_t():\n    assert eval('total(1)')\n", "eval"),
    ("from app import total\ndef test_t():\n    exec('x=1')\n    assert total(1)\n", "exec"),
    ("import numpy\nfrom app import total\ndef test_t():\n    assert total(1)\n", "outside the repo"),
    ("from app import total\n# http://example.org\ndef test_t():\n    assert total(1)\n", "URL"),
    ("from app import total\nB = '" + "QUJD" * 25 + "'\ndef test_t():\n    assert total(1)\n", "blob"),
    ("from app import total\nKEY = 'AKIA" + "IOSFODNN7EXAMPLQ'\ndef test_t():\n    assert total(1)\n", "secret"),
    ("from app import total\n" + "\n".join(f"x{i} = {i}" for i in range(90)) + "\ndef test_t():\n"
     "    assert total(1)\n", "max 80"),
    ("from app import other\ndef test_t():\n    assert other(1)\n", "doesn't call"),
    ("def test_t(:\n    total(1)\n", "valid Python"),
])
def test_bad_python_is_rejected(lint_mod, code, problem):
    problems = lint_mod.lint_test(code, "python", OWN, "pytest", "total")
    assert any(problem in p for p in problems), problems


def test_re_compile_is_not_mistaken_for_compile(lint_mod):
    code = "import re\nfrom app import total\ndef test_t():\n    assert re.compile('a').match(str(total(1)))\n"
    assert lint_mod.lint_test(code, "python", OWN, "pytest", "total") == []


def test_javascript_and_go_imports(lint_mod):
    ok_ts = "import { clamp } from './util';\nimport { test, expect } from 'vitest';\ntest('c', () => expect(clamp(-1)).toBe(0));\n"
    assert lint_mod.lint_test(ok_ts, "typescript", set(), "vitest", "clamp") == []
    bad_ts = ok_ts + "const cp = require('child_process');\nimport axios from 'axios';\n"
    assert lint_mod.lint_test(bad_ts, "typescript", set(), "vitest", "clamp")
    ok_go = 'package util\n\nimport (\n\t"testing"\n\t"example.com/m/internal/x"\n)\n\nfunc TestClamp(t *testing.T) {\n\tif Clamp(-1) != 0 {\n\t\tt.Fatal("x")\n\t}\n}\n'
    assert lint_mod.lint_test(ok_go, "go", {"example.com/m"}, "go test", "Clamp") == []
    assert lint_mod.lint_test(ok_go.replace('"testing"', '"testing"\n\t"os/exec"'), "go", {"example.com/m"},
                              "go test", "Clamp")
