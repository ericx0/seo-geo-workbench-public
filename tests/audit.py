import runpy
from pathlib import Path
import tempfile
import unittest.mock as m
mod = runpy.run_path("scripts/autoseo-feishu-daily.py")
with tempfile.TemporaryDirectory() as tmp:
    fn = mod["read_group_id"]
    with m.patch.dict(fn.__globals__, CONTROL_DB=Path(tmp) / "missing.sqlite", log=lambda message:None):
        assert fn() == ""
    main = mod["main"]
    with m.patch.dict(main.__globals__, read_group_id=lambda:"", read_env=lambda _:{"FEISHU_APP_ID":"test","FEISHU_APP_SECRET":"test"}, build_report=lambda:"test", log=lambda msg:None, get_token=m.Mock(side_effect=AssertionError)):
        assert main() == 2
print("未绑定群时拒绝发送")

# 合成群、应用和项目，全程离线。
with tempfile.TemporaryDirectory() as tmp:
    group = "oc_" + "a" * 32
    moved = "oc_" + "b" * 32
    pin = Path(tmp)/"pin"
    env = {"FEISHU_APP_ID":"test","FEISHU_APP_SECRET":"test"}
    token,send=m.Mock(return_value="test"),m.Mock(return_value={"code":0})
    with m.patch.dict(main.__globals__, PROJECT_ID="prj_demo",BINDING_FILE=pin,read_env=lambda _:env,
                      build_report=lambda:"模拟",log=lambda _:None,get_token=token,send_text=send):
        with m.patch.dict(main.__globals__,read_group_id=lambda:group):
            assert main()==2
        pin.write_text(mod["binding_digest"]("test",group),encoding="ascii")
        for invalid in [moved,"", "  ", "bad"]:
            with m.patch.dict(main.__globals__,read_group_id=lambda:invalid):
                assert main()==2
        token.assert_not_called()
        with m.patch.dict(main.__globals__,read_group_id=m.Mock(side_effect=[group,moved])):
            assert main()==2
        send.assert_not_called()
        with m.patch.dict(main.__globals__,read_group_id=lambda:group):
            assert not mod["approved_group"]("another")
            with m.patch.dict(main.__globals__,PROJECT_ID="prj_changed"):
                assert main()==2
            assert main()==0
        send.assert_called_once_with("test",group,"模拟")
        assert mod["NoRedirect"]().redirect_request() is None
print("群变更、应用及项目变更、发信前复核与模拟投递通过")

def simulated_query(sql):
    if "FROM ai_runs " in sql:
        assert "error IS NOT NULL" in sql
        return [["failed","1","0","1","0","t","12-26"]]
    if "FROM integrations " in sql:
        assert "last_error IS NOT NULL" in sql
        return [["测试","failed","12-26","t"]]
    return []

with m.patch.dict(main.__globals__, PROJECT_ID="prj_demo", psql=simulated_query, scalar=lambda *args:"0"):
    assert mod["build_report"]().count("请在本机核查")==2
print("日报仅显示错误状态")
