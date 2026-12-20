# KYNO · Result Check

Check the format of existing KYNO metric records locally. This preview reads UTF-8 JSON Lines and reports counts and line numbers. It never uploads files or computes scores. The v1 format currently recognizes `pdockq2`.

## Try it

Use Python 3.11 or later. Keep [result_check.py](result_check.py) and [metric-result.schema.json](metric-result.schema.json) together. The checker uses only the Python standard library. Run these commands from this directory. On Windows, replace `python3` with `py -3`.

```sh
python3 result_check.py --example
python3 result_check.py report.jsonl --json
```

The first command checks three synthetic records shipped in the schema. The second expects your own report. Use `-` as the filename to read standard input.

```text
Format valid | 3 records
ok 1  not_available 1  failed 1  invalid 0
```

**Format valid** means the records conform to the format. One record in this example reports a failure. No claim is made about completeness or the scientific validity of the values.

## Record format

Each line describes one observation. Keep the record and scope identifiers separate. The source includes its own version. Use opaque identifiers without paths or private content.

```json
{"schema":1,"metric":"pdockq2","record_id":"example-1","scope_id":"part-1","source":"example@1.0","status":"ok","value":0}
```

| Status | Value | Reason |
| --- | --- | --- |
| `ok` | JSON number, including zero | Omit the field |
| `not_available` | `null` | `not_reported`, `not_applicable` or `incomplete` |
| `failed` | `null` | `calculation_error` or `invalid_output` |

`invalid` counts malformed lines. Empty lines, repeated keys, extra fields and nonstandard numbers are rejected. A physical line may contain at most 65,536 bytes including its line ending. Each line counts once, even when records repeat. Diagnostics cover the first ten bad lines without printing their contents. The checker continues through the file.

| Exit | Meaning |
| --- | --- |
| 0 | Nonempty file with valid records, including any reported failures |
| 1 | Empty file or at least one malformed record |
| 2 | Invalid arguments, unreadable file or unavailable schema |

## Tests

Run `python3 -IB review/test_result_check.py` for offline command tests. The optional `python3 -IB review/check_metric_result.py` uses the separate `jsonschema` package with Draft 2020-12 support to verify the same fixtures against the published schema.

## 中文说明

这是一个离线结果格式检查工具。用 `--example` 查看三条虚构记录。检查自己的文件时，每行写一条 JSON 记录。程序只输出汇总、行号和错误类别，不修改原文件，不连接服务器，也不计算 pDockQ2。

示例中有一条数值、一条缺失、一条已报告的失败，三条记录的格式都正确。零值保留。断网本身不能作为计算失败的依据。新增指标时先定义独立标识、单位和适用范围，再用正反样例验证。登记名称不会自动安装计算程序。
