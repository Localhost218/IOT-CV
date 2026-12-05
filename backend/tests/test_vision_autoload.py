"""Nạp model AI tách khỏi TELEMETRY_AUTOSTART, và giới hạn luồng ORT trên máy CPU ít lõi.

Web demo trên EC2 (infra/) chạy TELEMETRY_AUTOSTART=0 vì không có drone; trước 05/12/2026 cờ
đó tắt luôn việc nạp model, nên web công khai báo mọi model "chưa nạp".
"""

from __future__ import annotations

import pytest

pytest.importorskip("onnxruntime")
from onnx import TensorProto, helper  # noqa: E402

from backend import app as app_module  # noqa: E402
from backend import config  # noqa: E402
from backend.vision.model_bundle import open_session  # noqa: E402


@pytest.mark.parametrize(
    ("autostart", "autoload", "expected"),
    [
        ("0", None, False),  # bộ test: mặc định theo autostart, không nạp model
        ("1", None, True),  # laptop bay thật: như trước
        ("0", "1", True),  # web demo EC2: không drone nhưng có AI
        ("1", "0", False),  # tắt riêng AI khi bay
        ("0", "bat", False),  # giá trị lạ: giữ mặc định, không bật bừa
    ],
)
def test_vision_autoload(monkeypatch, autostart, autoload, expected):
    monkeypatch.setenv("TELEMETRY_AUTOSTART", autostart)
    if autoload is None:
        monkeypatch.delenv("VISION_AUTOLOAD", raising=False)
    else:
        monkeypatch.setenv("VISION_AUTOLOAD", autoload)
    assert app_module._vision_autoload_enabled() is expected


def _identity_model(path):
    x = helper.make_tensor_value_info("x", TensorProto.FLOAT, [1])
    y = helper.make_tensor_value_info("y", TensorProto.FLOAT, [1])
    graph = helper.make_graph([helper.make_node("Identity", ["x"], ["y"])], "g", [x], [y])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    path.write_bytes(model.SerializeToString())
    return path


@pytest.mark.parametrize(("threads", "expected"), [(1, 1), (0, 0)])
def test_open_session_gioi_han_luong(monkeypatch, tmp_path, threads, expected):
    monkeypatch.setattr(config, "VISION_ORT_THREADS", threads)
    session = open_session(_identity_model(tmp_path / "m.onnx"), ["CPUExecutionProvider"])
    assert session.get_session_options().intra_op_num_threads == expected
