"""设置页：DeepSeek 配置状态、连接测试与本月用量。密钥只在本机文件中，界面不显示也不接收密钥输入。"""
from datetime import datetime
from hashlib import sha256

import streamlit as st

from tutoros import __version__
from tutoros.llm import LLMError, misnamed_secret_files, usage_summary
from tutoros.prep_ui import ROOT, get_client, usage_log_path


def render_settings(db_path) -> None:
    st.subheader("DeepSeek 模型")
    try:
        client = get_client(db_path)
    except LLMError as exc:
        st.error(str(exc))
        client = None
    if client:
        s = client.settings
        identity = (s.base_url, s.model, sha256(s.api_key.encode()).digest())
        result = st.session_state.get("model_connection_check", {})
        status_line = st.empty()
        if st.button("测试连接", key="llm_test"):
            try:
                client.chat([{"role": "user", "content": "请只回复：连接成功"}], purpose="connection_test",
                            json_mode=False, max_tokens=10, temperature=0)
            except LLMError as exc:
                ok, message = False, str(exc)
            else:
                ok, message = True, ""
            result = {"identity":identity, "ok":ok, "message":message, "when":datetime.now().strftime("%m-%d %H:%M")}
            st.session_state["model_connection_check"] = result
        if result.get("identity") != identity:
            status_line.write("已配置 · 本次打开后尚未测试")
        elif result["ok"]:
            status_line.success("连接成功 · " + result["when"])
        else:
            status_line.error(f"连接失败 · {result['when']}　{result['message']}")
        with st.expander("模型与本月用量"):
            st.caption(f"生成 · {s.model}　审题 · {s.review_model}")
            usage = usage_summary(usage_log_path(db_path))
            st.write(f"调用 {usage['calls']} 次，输入 {usage['prompt_tokens']:,} tokens，输出 {usage['completion_tokens']:,} tokens。")
    else:
        st.write("尚未配置 DeepSeek 密钥")
        if wrong := misnamed_secret_files(ROOT):
            st.warning("发现名字不对的配置文件：" + "、".join(wrong) + "。文件名必须正好是 secrets.toml，"
                       "请改名后按 F5 刷新。若 Windows 隐藏了扩展名，可在资源管理器“查看”中勾选“文件扩展名”再检查。")
        with st.expander("配置方法"):
            st.markdown(
                "在 `.streamlit` 文件夹中复制 `secrets.toml.example`，"
                "将副本命名为 `secrets.toml`。填写 `api_key` 后刷新页面。"
            )


def render_about():
    st.caption(f"TutorOS V{__version__}")
    st.write("数据保存在本机。使用 DeepSeek 时，学生姓名会替换为代号，教师私人备注默认不发送。")
    st.write("调用前请检查自由文字中的学校、电话和住址。本机用量日志仅记录时间、用途和用量。")
