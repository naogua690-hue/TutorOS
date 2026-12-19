"""API connection and subject-pack library shared by first run and settings."""
from dataclasses import replace
from pathlib import Path

import streamlit as st

from tutoros.ai_task import AITaskError
from tutoros.library_jobs import _client
from tutoros.llm import DeepSeekClient, LLMError, load_settings
from tutoros.local_api import provider_settings, save_credentials
from tutoros.pack_draft import STAGES, draft_pack
from tutoros.subject_packs import OFFICIAL, activate_pack, enable_official, import_pack, installed_packs


ROOT = Path(__file__).resolve().parents[1]


def connection_form(db_path, *, key_prefix):
    try:
        configured = load_settings(ROOT, db_path)
    except LLMError as exc:
        configured = None
        st.warning(str(exc))
    log = Path(db_path).parent / "llm_usage.jsonl"
    providers = list(dict.fromkeys(["DeepSeek", "OpenAI", *([configured.provider] if configured else [])]))
    form_key = f"{key_prefix}_connection"
    with st.form(form_key, clear_on_submit=True, border=False):
        provider = st.selectbox("服务商", providers, index=providers.index(configured.provider) if configured else 0)
        api_key = st.text_input("API Key", type="password",
                                placeholder="已配置，可留空测试" if configured else "粘贴服务商密钥")
        clicked = st.form_submit_button("测试连接", type="primary")
    if clicked:
        try:
            if configured and configured.provider == provider:
                settings = replace(configured, api_key=api_key.strip()) if api_key.strip() else configured
            else:
                settings = provider_settings(provider, api_key)
            client = DeepSeekClient(settings, usage_log=log)
            with st.spinner("正在连接服务商…"):
                reply = client.chat([{"role": "user", "content": "只回复 OK。"}], purpose="connection_test",
                                    json_mode=False, max_tokens=32, timeout=15)
                if not reply.content.strip():
                    raise LLMError("服务商返回为空，请检查账户及模型状态。")
            if api_key:
                save_credentials(db_path, settings)
            st.session_state[f"{key_prefix}_connected"] = provider
        except (LLMError, ValueError) as exc:
            st.session_state.pop(f"{key_prefix}_connected", None)
            st.error(str(exc))
    if connected := st.session_state.get(f"{key_prefix}_connected"):
        st.success(f"{connected} 已连接")
    return bool(connected)


def pack_library(db_path, *, opened, key_prefix):
    official, ai, external = st.tabs(("官方精选包库", "AI 生成轻学科包", "导入外部 ZIP"),
                                    key=f"{key_prefix}_pack_tab", on_change="rerun")
    if official.open:
        with official, st.form(f"{key_prefix}_official", border=False):
            selected = st.pills("选择学科包", tuple(OFFICIAL), format_func=OFFICIAL.__getitem__,
                                selection_mode="multi")
            if st.form_submit_button("启用所选学科包", type="primary"):
                if not selected:
                    st.error("请至少选择一个学科包。")
                else:
                    try:
                        enabled = [enable_official(db_path, scope) for scope in selected]
                    except (ValueError, OSError) as exc:
                        st.error(str(exc))
                    else:
                        opened(enabled[0], "所选学科包已启用。")
    if ai.open:
        with ai, st.form(f"{key_prefix}_draft", border=False):
            region = st.text_input("地区", placeholder="如浙江温州", max_chars=40)
            stage = st.selectbox("学段", STAGES, index=1)
            subject = st.text_input("学科", placeholder="如语文", max_chars=40)
            edition = st.text_input("教材版本", placeholder="如统编版", max_chars=40)
            if st.form_submit_button("生成并启用轻学科包", type="primary"):
                try:
                    with st.spinner("正在生成章节、方法卡与排版档位…"):
                        scope, elapsed = draft_pack(db_path, _client(db_path), region=region, stage=stage,
                                                    subject=subject, edition=edition)
                except (ValueError, AITaskError, LLMError) as exc:
                    st.error(str(exc))
                else:
                    opened(scope, f"轻学科包已启用 · {elapsed:.1f} 秒 · 章节与方法卡待教师核对。")
    if external.open:
        with external, st.form(f"{key_prefix}_external", border=False):
            upload = st.file_uploader("学科包 ZIP", type=["zip"])
            if st.form_submit_button("校验并启用", type="primary"):
                try:
                    if upload is None:
                        raise ValueError("请先选择学科包 ZIP。")
                    scope, added = import_pack(db_path, upload.getvalue())
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    opened(scope, "学科包已导入。" if added else "该学科包版本已存在。")


def cold_start(db_path, opened, *, preset="blank"):
    with st.container(key="cold_start"):
        st.title("开始使用 TutorOS")
        step = st.session_state.get("welcome_step", 1)
        if step == 1:
            st.subheader("接通 API" if preset == "math" else "1 / 2 · 接通 API")
            connected = connection_form(db_path, key_prefix="welcome")
            if st.button("下一步", disabled=not connected, type="primary"):
                if preset == "math":
                    try:
                        scope = enable_official(db_path, "math")
                    except (ValueError, OSError) as exc:
                        st.error(str(exc))
                    else:
                        opened(scope, "温州浙教版初中数学已启用。")
                    return
                st.session_state["welcome_step"] = 2
                st.rerun()
        else:
            st.subheader("2 / 2 · 启用第一个学科")
            pack_library(db_path, opened=opened, key_prefix="welcome")
            if st.button("返回接通 API", type="tertiary"):
                st.session_state["welcome_step"] = 1
                st.rerun()


def manage_packs(db_path, opened):
    st.subheader("已安装")
    for pack in installed_packs(db_path):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.text(f"{pack['name']} · {pack['id']} · v{pack['version']}")
            if pack["active"]:
                st.badge("使用中", color="green")
            elif st.button("启用", key=f"activate_{pack['id']}_{pack['version']}"):
                activate_pack(db_path, pack["subject_id"], pack["id"], pack["version"])
                opened(pack["subject_id"], "学科包版本已切换。")
    st.subheader("添加学科包")
    pack_library(db_path, opened=opened, key_prefix="manage")
