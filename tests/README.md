# Tests

先探测并验证解释器：

```powershell
$PY = & .\scripts\find_python.ps1
& $PY .\scripts\check_env.py
```

Run the fast suite with:

```powershell
& $PY -m unittest discover -s tests -v
```

若已有明确解释器，可跳过探测并直接运行 `check_env.py`，但不得写死某台机器的
`.workbuddy-ai` 或其他个人目录路径。

Large real-drawing tests are skipped by default. Enable them explicitly:

```powershell
$env:RUN_HEAVY_TESTS = "1"
& $PY -m unittest tests.integration.test_real_drawings -v
```

Generated test files stay in the system temporary directory and are removed by
each test's temporary-directory context.
