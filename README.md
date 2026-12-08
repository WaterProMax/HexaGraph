# workspace

静态页面 `index.html` 及其 pytest 内容校验用例。

## 运行说明

前置条件：已安装 Python（3.8+）与 pytest。

在项目根目录执行：

```bash
pytest
```

或等价地：

```bash
python -m pytest
```

pytest 会自动收集并运行 `tests/` 下的用例（如 `tests/test_index.py`、`tests/test_readme.py`）。

除 pytest 外，本项目无其他第三方依赖（测试仅使用标准库 `pathlib`、`re` 与 pytest）。