# -*- coding: utf-8 -*-
"""设置页：API 配置 / 调度 / 主题 / 日志级别（v7 收拢为一个页，不再分 5 个 tab）。"""
import logging

import dearpygui.dearpygui as dpg

from core.config import config_store
from core.locators import MODE_LABELS
from services.scheduler import normalize_time
from ui.theme import C_AMBER, C_TEXT_DIM
from ui.widgets import (TagStore, show_toast, page_header, list_templates)


class SettingsPage:
    """需要注入：apply_theme(name) / scheduler（配置写回后同步调度器）。"""

    def __init__(self, tags: TagStore, apply_theme, scheduler):
        self.tags = tags
        self.apply_theme = apply_theme
        self.scheduler = scheduler

    def build(self):
        cfg = config_store.get()

        page_header("设置", "API / 调度 / 外观")

        with dpg.child_window(width=680, height=250, border=True):
            dpg.add_text("和风天气 API", color=C_AMBER)
            self.tags.set('api_host',
                          dpg.add_input_text(label="API Host", width=400,
                                             default_value=cfg.get('api_host', '')))
            self.tags.set('api_key',
                          dpg.add_input_text(label="API Key", password=True, width=400,
                                             default_value=cfg.get('api_key', '')))
            dpg.add_button(label="测试连接", width=120, height=28,
                           callback=self._test_qweather)
            dpg.add_button(label="保存", width=90, height=28,
                           callback=self._save_api)
            env_name = config_store.env_source('api_key')
            if env_name:
                dpg.add_text(f"密钥来自环境变量 {env_name}（不落盘）",
                             color=C_TEXT_DIM)

        dpg.add_spacer(height=12)
        with dpg.child_window(width=680, height=216, border=True):
            dpg.add_text("调度", color=C_AMBER)
            self.tags.set('sched_enabled',
                          dpg.add_checkbox(label="启用每日调度",
                                           default_value=cfg.get('scheduler_enabled', True)))
            self.tags.set('sched_time',
                          dpg.add_input_text(label="执行时间 (HH:MM)", width=160,
                                             default_value=cfg.get('schedule_time', '08:00')))
            dpg.add_button(label="保存调度", width=120, height=28,
                           callback=self._save_scheduler)

        dpg.add_spacer(height=12)
        with dpg.child_window(width=680, height=216, border=True):
            dpg.add_text("外观与日志", color=C_AMBER)
            self.tags.set('theme_combo',
                          dpg.add_combo(["暗色", "亮色"], width=120,
                                        default_value=cfg.get('ui', {}).get('theme', '暗色'),
                                        callback=self._on_theme_change))
            self.tags.set('log_level',
                          dpg.add_combo(["DEBUG", "INFO", "WARNING"], width=120,
                                        label="日志级别",
                                        default_value=cfg.get('log_level', 'INFO')))
            dpg.add_button(label="保存并应用", width=120, height=28,
                           callback=self._save_logging)

        dpg.add_spacer(height=12)
        self._build_recognition(cfg)

    # ─── 识别配置（OCR / 图像匹配） ───

    def _build_recognition(self, cfg):
        """识别配置：引擎 + 全局模式 + 每个目标的识别方式。"""
        targets = cfg.get('targets') or {}
        tpl_names = list_templates()

        with dpg.child_window(width=680, height=-1, border=True):
            dpg.add_text("识别方式", color=C_AMBER)
            dpg.add_text("抖音改版时在这里换识别方式，不用改代码："
                         "文字认不出就换模板图，模板也失效还有坐标兜底。",
                         color=C_TEXT_DIM, wrap=640)

            with dpg.group(horizontal=True):
                self.tags.set('ocr_engine',
                              dpg.add_combo(
                                  ["本地RapidOCR", "百度云OCR", "不用OCR(仅图像匹配)"],
                                  width=190,
                                  default_value=self._engine_label(
                                      cfg.get('ocr_engine', 'rapidocr'))))
                dpg.add_text("全局识别模式", color=C_TEXT_DIM)
                self.tags.set('recognition_mode',
                              dpg.add_combo(
                                  list(MODE_LABELS.values()), width=190,
                                  default_value=MODE_LABELS.get(
                                      cfg.get('recognition_mode', 'auto'),
                                      MODE_LABELS['auto'])))

            dpg.add_spacer(height=8)
            with dpg.table(header_row=True, borders_innerH=True,
                           row_background=True, width=660):
                dpg.add_table_column(label="目标")
                dpg.add_table_column(label="文字候选(逗号分隔)")
                dpg.add_table_column(label="模板图")
                dpg.add_table_column(label="模式")
                for name, spec in targets.items():
                    with dpg.table_row():
                        dpg.add_text(name)
                        self.tags.set(f'tgt_text_{name}',
                                      dpg.add_input_text(
                                          width=-1,
                                          default_value=",".join(
                                              spec.get('text') or []),
                                          hint="消息,私信"))
                        self.tags.set(f'tgt_tpl_{name}',
                                      dpg.add_input_text(
                                          width=-1,
                                          default_value=",".join(
                                              spec.get('templates') or []),
                                          hint="control_images/x.png"))
                        self.tags.set(f'tgt_mode_{name}',
                                      dpg.add_combo(
                                          list(MODE_LABELS.values()), width=150,
                                          default_value=MODE_LABELS.get(
                                              spec.get('mode', 'auto'),
                                              MODE_LABELS['auto'])))

            dpg.add_spacer(height=6)
            with dpg.group(horizontal=True):
                dpg.add_button(label="保存识别配置", width=140, height=28,
                               callback=self._save_recognition)
                dpg.add_button(label="模板图体检", width=120, height=28,
                               callback=self._check_templates)
                dpg.add_text(f"模板图库: {len(tpl_names)} 张（control_images/）",
                             color=C_TEXT_DIM)

    @staticmethod
    def _engine_label(engine: str) -> str:
        return {"rapidocr": "本地RapidOCR", "baidu": "百度云OCR",
                "none": "不用OCR(仅图像匹配)"}.get(engine, "本地RapidOCR")

    @staticmethod
    def _engine_value(label: str) -> str:
        return {"本地RapidOCR": "rapidocr", "百度云OCR": "baidu",
                "不用OCR(仅图像匹配)": "none"}.get(label, "rapidocr")

    def _save_recognition(self, sender=None, app_data=None):
        cfg = config_store.get()
        cfg['ocr_engine'] = self._engine_value(
            dpg.get_value(self.tags.get('ocr_engine')))
        mode_label = dpg.get_value(self.tags.get('recognition_mode'))
        for val, lab in MODE_LABELS.items():
            if lab == mode_label:
                cfg['recognition_mode'] = val
                break

        targets = dict(cfg.get('targets') or {})
        for name in list(targets.keys()):
            t_key = f'tgt_text_{name}'
            p_key = f'tgt_tpl_{name}'
            m_key = f'tgt_mode_{name}'
            if not self.tags.exists(t_key):
                continue
            texts = [t.strip() for t in
                     dpg.get_value(self.tags.get(t_key)).split(',') if t.strip()]
            tpls = [t.strip() for t in
                    dpg.get_value(self.tags.get(p_key)).split(',') if t.strip()]
            spec = dict(targets[name])
            if texts:
                spec['text'] = texts
            else:
                spec.pop('text', None)
            if tpls:
                spec['templates'] = tpls
            else:
                spec.pop('templates', None)
            ml = dpg.get_value(self.tags.get(m_key))
            for val, lab in MODE_LABELS.items():
                if lab == ml:
                    spec['mode'] = val
                    break
            targets[name] = spec
        cfg['targets'] = targets
        config_store.save(cfg)
        show_toast("识别配置已保存")

    def _check_templates(self, sender=None, app_data=None):
        """跑模板图体检（子进程，不卡界面）。"""
        import subprocess
        import sys
        from core.config import project_path
        show_toast("正在体检，结果见控制台 / run.log")
        subprocess.Popen([sys.executable, "tools/capture_target.py", "check"],
                         cwd=project_path("."))

    # ─── 回调 ───

    def _save_api(self, sender=None, app_data=None):
        """保存 API Host / Key。

        环境变量已提供密钥时，这里输入的值会被 save() 的保护逻辑还原
        —— 明文密钥不落盘。提示用户改环境变量而不是改这里。
        """
        host = dpg.get_value(self.tags.get('api_host')).strip()
        key = dpg.get_value(self.tags.get('api_key')).strip()
        cfg = config_store.get()
        cfg['api_host'] = host
        env_name = config_store.env_source('api_key')
        if env_name:
            # 环境变量是密钥的唯一来源：这里输的明文不落盘（运行时也用不上，
            # 环境变量优先级更高）。要换密钥请改环境变量。
            config_store.save(cfg)
            show_toast(f"Host 已保存；密钥由环境变量 {env_name} 提供，不落盘")
        else:
            if key:
                cfg['api_key'] = key
            config_store.save(cfg)
            show_toast("API 配置已保存")

    def _test_qweather(self, sender=None, app_data=None):
        import requests
        host = dpg.get_value(self.tags.get('api_host')).strip()
        key = dpg.get_value(self.tags.get('api_key')).strip()
        if not key:
            # 输入框为空但环境变量里配了密钥：用运行时的那个
            key = config_store.get_api_key()
        if not host or not key:
            show_toast("请先填 Host 和 Key")
            return
        try:
            r = requests.get(f"https://{host}/v7/weather/now",
                             params={'location': '101010100', 'key': key}, timeout=5)
            d = r.json()
            if str(d.get('code')) == '200':
                show_toast(f"连接成功 · 北京当前: {d['now']['text']} {d['now']['temp']}℃")
            else:
                show_toast(f"错误码: {d.get('code')}")
        except Exception as e:
            show_toast(f"失败: {e}")

    def _save_scheduler(self, sender=None, app_data=None):
        sched_time = normalize_time(dpg.get_value(self.tags.get('sched_time')))
        if sched_time is None:
            show_toast("时间格式应为 HH:MM，如 08:00")
            return
        enabled = bool(dpg.get_value(self.tags.get('sched_enabled')))
        cfg = config_store.get()
        cfg['scheduler_enabled'] = enabled
        cfg['schedule_time'] = sched_time
        config_store.save(cfg)
        self.scheduler.configure(enabled=enabled, time_str=sched_time)
        dpg.set_value(self.tags.get('sched_time'), sched_time)
        show_toast(f"调度已保存: {sched_time}" if enabled else "调度已禁用")

    def _on_theme_change(self, sender=None, app_data=None):
        theme = dpg.get_value(self.tags.get('theme_combo'))
        self.apply_theme(theme)
        cfg = config_store.get()
        cfg.setdefault('ui', {})['theme'] = theme
        config_store.save(cfg)
        show_toast(f"已切换到{theme}主题")

    def _save_logging(self, sender=None, app_data=None):
        level = dpg.get_value(self.tags.get('log_level'))
        cfg = config_store.get()
        cfg['log_level'] = level
        config_store.save(cfg)
        config_store.apply_log_level()
        show_toast(f"日志级别已应用: {level}")
