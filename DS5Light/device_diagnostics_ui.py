"""Explicit device checks in a modal dialog; idle application does no extra work."""
from thread_start import start_thread
from dataclasses import asdict
import json
import math
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from ui_controls import RoundedCard
from pathlib import Path

from studio_i18n import text as tr
from studio_power import blocked
from studio_settings_protocol import PartialApplyError
from device_diagnostics import (collect_snapshot, measure_reports, run_output_test,
                                with_selected_device, RUMBLE_TEST_MODES, ROUTE_CHANGED, audio_recovery_candidates,
                                finish_speaker_measurement, speaker_checkpoint, audio_signal_guidance)


TEST_NAMES = dict(haptic_left='왼쪽 햅틱', haptic_right='오른쪽 햅틱', speaker='스피커',
                  rumble_left='왼쪽 일반 진동', rumble_right='오른쪽 일반 진동',
                  rumble_both='양쪽 일반 진동', trigger_left='L2 저항', trigger_right='R2 저항')

XBOX_UNAVAILABLE_TESTS = frozenset(('timing','axes','exclusive_replay','optimizer_write','intensity_write'))

class DeviceDiagnosticsDialog:
    def __init__(self, app):
        self.app = app
        self.busy = False
        self.preview_visible = False
        self.preview_epoch = 0
        self.optimizer_result = None
        self.route_receipt = None
        self.intensity_receipt = None
        self.signal_result = None
        self.signal_context = None
        self.pc_gain_restore = None
        self.closing = False
        self.cancel = threading.Event()
        self.results = queue.SimpleQueue()
        self.report = None
        self.timing = None
        self.job = None
        self.close_job = None
        self.test_results = []
        self.measurements = []
        self.last_test = None
        self.input_monitor=None
        self.input_job=None
        self.input_state=None
        self.window = tk.Toplevel(app.root)
        self.window.title(tr('장치 진단 시험'))
        self.window.transient(app.root)
        self.window.configure(bg='#101010')
        app.root.update_idletasks()
        self.window.geometry(f'980x790{app.root.winfo_x():+d}{app.root.winfo_y():+d}')
        self.window.minsize(920, 760)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        from studio_dialogs import _styles, _theme
        _styles(self.window)
        style=ttk.Style(self.window)
        style.configure('Diagnostic.TButton', background='#2b2b29', foreground='#eee9df', padding=(10,7), font=('맑은 고딕',10), borderwidth=1, relief='solid')
        style.layout('Diagnostic.TButton', [('Button.border', {'sticky':'nswe', 'children':[('Button.padding', {'sticky':'nswe','children':[('Button.label',{'sticky':'nswe'})]})]})])
        style.map('Diagnostic.TButton', background=[('disabled','#1e1e1d'),('active','#4c422b')], foreground=[('disabled','#77736a')], bordercolor=[('active','#d6ad52'),('!active','#595953')])
        self.window.bind('<Map>', lambda event: self.window.after_idle(
            lambda: _theme(self.window)) if event.widget is self.window else None, add='+')
        body = tk.Frame(self.window, bg='#101010', padx=16, pady=16)
        body.pack(fill='both', expand=True)
        body.columnconfigure(0,weight=1)
        body.rowconfigure(2,weight=1)
        self.identity_text = tk.StringVar(value=tr('상태 새로 고침으로 장치를 확인하세요.'))
        tk.Label(body, textvariable=self.identity_text, bg='#101010', fg='#d6ad52',
                 font=('맑은 고딕', 11, 'bold'), anchor='w').grid(row=0,column=0,sticky='ew')
        notice=RoundedCard(body,background='#101010',surface='#29251a',outline='#b59548',inset_x=12,inset_y=8,radius=7)
        notice.grid(row=1,column=0,sticky='ew',pady=(10,12))
        tk.Label(notice.content,text='ⓘ  '+tr('출력 시험 전 게임과 다른 앱의 Pico 오디오 출력을 중지하세요.'),
                 bg='#29251a',fg='#e7d49c',anchor='w',font=('맑은 고딕',10)).pack(fill='x')
        content = tk.Frame(body, bg='#101010')
        content.grid(row=2,column=0,sticky='nsew')
        content.columnconfigure(0, weight=3, uniform='diagnostics')
        content.columnconfigure(1, weight=2, uniform='diagnostics')
        content.rowconfigure(0, weight=1)
        left_host = self.card(content, '')
        left_host.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        diagram_host = left_host.content
        right = tk.Frame(content, bg='#101010')
        right.grid(row=0, column=1, sticky='nsew')
        diagram_host.columnconfigure(0, weight=1)
        diagram_host.rowconfigure(0, weight=1)
        self.diagram = tk.Canvas(diagram_host, height=205, bg='#151515', highlightthickness=0)
        self.diagram.grid(row=0, column=0, sticky='nsew', pady=(0, 8))
        self.diagram.bind('<Configure>', lambda _: self.draw_controller())
        left = tk.Frame(diagram_host, bg='#151515')
        left.grid(row=1, column=0, sticky='ew')
        self.buttons = []
        for title, actions in [
            ('∿ 햅틱', [('왼쪽', 'haptic_left'), ('오른쪽', 'haptic_right')]),
            ('≋ 일반 진동', [('왼쪽', 'rumble_left'), ('오른쪽', 'rumble_right'), ('양쪽', 'rumble_both')]),
            ('↗ 트리거', [('L2 저항', 'trigger_left'), ('R2 저항', 'trigger_right')]),
            ('♫ 스피커', [('스피커 시험', 'speaker')])]:
            row_host = self.card(left, '', inset=7)
            row_host.pack(fill='x', pady=4)
            row = row_host.content
            tk.Label(row, text=tr(title), bg='#151515', fg='#eee9df', font=('맑은 고딕',10,'bold'), width=11, anchor='w').pack(side='left')
            for label, kind in actions:
                button = ttk.Button(row, text=tr(label), style='Diagnostic.TButton',
                                    command=lambda k=kind: self.test(k), width=8)
                button.pack(side='left', fill='x', expand=True, padx=(4, 0))
                self.buttons.append(button)
            if title == '≋ 일반 진동':
                self.rumble_labels = tuple(
                    tr('클래식' if mode == 'classic' else '개선형') + f' · {strength}/255'
                    for mode, strength in RUMBLE_TEST_MODES)
                self.rumble_choice = ttk.Combobox(left, values=self.rumble_labels, state='disabled')
                self.rumble_choice.current(0)
                self.rumble_choice.pack(fill='x', pady=(0, 4))
        self.output_buttons=list(self.buttons)
        tk.Label(left, text=tr('출력 시험은 최대 2초입니다.\n오디오햅틱을 끄고 앱 캡처를 정지하세요.'),
                 bg='#151515', fg='#aaa393', anchor='w', justify='left').pack(fill='x', pady=(6, 0))
        self.signal_button = ttk.Button(left, text=tr('WAV DSP 신호 비교'),
            command=self.signal_preview, style='Diagnostic.TButton')
        self.signal_button.pack(fill='x', pady=(6, 0))
        self.buttons.append(self.signal_button)
        self.pc_gain_button = ttk.Button(left, text=tr('PC 게인 후보 적용'), command=self.apply_pc_gain,
                                         style='Diagnostic.TButton', state='disabled')
        self.buttons.append(self.pc_gain_button)
        self.studio_tools_button = ttk.Button(left, text=tr('Studio 개발 진단 열기'),
            command=self.toggle_studio_tools, style='Diagnostic.TButton')
        self.studio_tools_button.pack(fill='x', pady=(6, 0))
        self.studio_tools = tk.Frame(left, bg='#151515')
        self.exclusive_button = ttk.Button(self.studio_tools, text=tr('Studio 독점 WAV 재생'),
            command=self.exclusive_replay, style='Diagnostic.TButton')
        self.exclusive_button.pack(fill='x', pady=(6, 0))
        self.buttons.append(self.exclusive_button)
        self.preview_button = ttk.Button(self.studio_tools, text=tr('DSP 최적화 미리보기'),
            command=self.optimizer_preview, style='Diagnostic.TButton')
        self.preview_button.pack(fill='x', pady=(6, 0))
        self.buttons.append(self.preview_button)
        self.route_button = ttk.Button(self.studio_tools, text=tr('후보 적용'), command=self.optimizer_write,
                                       style='Diagnostic.TButton', state='disabled')
        self.route_button.pack(fill='x', pady=(4, 0))
        self.buttons.append(self.route_button)
        self.intensity_button = ttk.Button(self.studio_tools, text=tr('Studio 강도 후보 적용'),
            command=self.optimizer_intensity_write, style='Diagnostic.TButton', state='disabled')
        self.intensity_button.pack(fill='x', pady=(4, 0))
        self.buttons.append(self.intensity_button)
        state_host = self.card(right, tr('▣ 장치 상태'))
        state_host.pack(fill='x', pady=(0, 12))
        state = state_host.content
        self.state_text = tk.StringVar(value=tr('무선 연결 · 미확인'))
        self.state_values=[]
        for title in ('무선 연결','Pico 오디오 스트림','전송 오류 · 누적'):
            line=tk.Frame(state,bg='#151515');line.pack(fill='x',pady=7)
            tk.Label(line,text=tr(title),bg='#151515',fg='#eee9df',font=('맑은 고딕',10)).pack(side='left')
            var=tk.StringVar(value='—');self.state_values.append(var)
            tk.Label(line,textvariable=var,bg='#151515',fg='#d6ad52',font=('맑은 고딕',10,'bold')).pack(side='right')
            tk.Frame(state,bg='#383835',height=1).pack(fill='x')
        button = ttk.Button(state, text=tr('상태 새로 고침'), command=self.snapshot, style='Diagnostic.TButton')
        button.pack(fill='x', pady=(10, 0));self.buttons.append(button);self.snapshot_button=button
        self.speaker_meter_button = ttk.Button(state, text=tr('오디오 전송 5초 검사'),
            command=lambda:self.snapshot(measure_speaker=True), style='Diagnostic.TButton')
        self.speaker_meter_button.pack(fill='x', pady=(6,0));self.buttons.append(self.speaker_meter_button)
        button = ttk.Button(state, text=tr('Pico 오디오 연결 복구'), command=self.select_audio_output, style='Diagnostic.TButton')
        button.pack(fill='x', pady=(6,0));self.buttons.append(button)
        self.audio_hint=tk.StringVar(value=tr('햅틱 효과가 있는 구간에서 오디오 전송 5초 검사를 실행하면 수신 없음과 무음 신호를 구분해 안내합니다.'))
        tk.Label(state,textvariable=self.audio_hint,bg='#151515',fg='#d6ad52',
                 wraplength=300,justify='left',anchor='w').pack(fill='x',pady=(10,0))
        timing_host = self.card(right, tr('◷ 입력 수신 검사'))
        timing_host.pack(fill='both', expand=True)
        timing = timing_host.content
        tests=tk.Frame(timing,bg='#151515');tests.pack(fill='x')
        button = ttk.Button(tests, text=tr('5초 검사 시작'), command=self.measure, style='Diagnostic.TButton')
        button.pack(side='left',fill='x',expand=True);self.buttons.append(button);self.measure_button=button
        self.axes_button=ttk.Button(tests,text=tr('스틱·트리거'),command=lambda:self.measure(axes=True),style='Diagnostic.TButton')
        self.axes_button.pack(side='left',fill='x',expand=True,padx=(4,0));self.buttons.append(self.axes_button)
        self.timing_text = tk.StringVar(value=tr('검사 후 입력 수신 결과를 표시합니다.'))
        tk.Label(timing, textvariable=self.timing_text, bg='#151515', fg='#d6ad52',
                 justify='left', anchor='w', wraplength=300).pack(fill='x', pady=12)
        metrics=tk.Frame(timing,bg='#151515');metrics.pack(fill='x',pady=(0,12))
        self.metric_values=[]
        for label in ('평균 수신 빈도','가장 긴 수신 간격'):
            cell=tk.Frame(metrics,bg='#151515');cell.pack(side='left',fill='x',expand=True)
            tk.Label(cell,text=tr(label),bg='#151515',fg='#eee9df',font=('맑은 고딕',9)).pack()
            value=tk.StringVar(value='—');self.metric_values.append(value)
            tk.Label(cell,textvariable=value,bg='#151515',fg='#d6ad52',font=('맑은 고딕',18,'bold')).pack(pady=(5,0))
        self.graph = tk.Canvas(timing, height=65, bg='#101010', highlightthickness=0)
        self.graph.pack(fill='x');self.graph.bind('<Configure>', lambda _: self.draw_intervals())
        tk.Label(timing, text=tr('PC에서 읽은 간격 · Bluetooth 지연과 다름'),
                 bg='#151515', fg='#aaa393', wraplength=290, justify='left').pack(anchor='w', pady=(8, 0))
        result_host = self.card(body, tr('✓ 시험 결과'), outline='#d6ad52')
        result_host.grid(row=3,column=0,sticky='ew',pady=(12,0))
        result = result_host.content
        self.status = tk.StringVar(value=tr('시험할 항목을 선택하세요.'))
        self.result_label=tk.Label(result, textvariable=self.status, bg='#151515', fg='#eee9df',
                 wraplength=820, justify='left', anchor='w',font=('맑은 고딕',10),pady=4)
        self.result_label.pack(fill='x')
        self.result_label.bind('<Configure>',lambda e:self.result_label.configure(wraplength=max(100,e.width-12)))
        row = tk.Frame(result, bg='#151515');row.pack(fill='x', pady=(8, 0))
        self.confirm_prompt=tk.StringVar(value=tr('실제 반응이 있었나요?'))
        tk.Label(row, textvariable=self.confirm_prompt, bg='#151515', fg='#aaa393').pack(side='left')
        self.confirm_buttons = []
        for label, felt in [('느껴짐', True), ('안 느껴짐', False)]:
            button = ttk.Button(row, text=tr(label), style='Diagnostic.TButton', state='disabled',
                                command=lambda value=felt: self.confirm_response(value))
            button.pack(side='left', padx=(8, 0));self.confirm_buttons.append(button)
        footer = tk.Frame(body, bg='#101010');footer.grid(row=4,column=0,sticky='ew',pady=(12,0))
        self.export_link = tk.Label(footer, text=tr('↓ 진단 로그 저장'), bg='#101010', fg='#aaa393',
                                    cursor='hand2', font=('맑은 고딕', 9, 'underline'), takefocus=True)
        self.export_link.pack(side='left')
        self.export_link.bind('<Button-1>', lambda _: self.export())
        self.export_link.bind('<Return>', lambda _: self.export())
        self.export_link.bind('<space>', lambda _: self.export())
        self.stop_button = ttk.Button(footer, text=tr('중지'), command=self.cancel.set,
                                      state='disabled', style='Diagnostic.TButton', width=10)
        self.stop_button.pack(side='right', padx=(8, 0))
        ttk.Button(footer, text=tr('닫기'), command=self.close,
                   style='Diagnostic.TButton', width=10).pack(side='right')
        self.update_test_buttons()
        from studio_settings_ui import FieldTip
        FieldTip(self.exclusive_button,lambda:self.xbox_unavailable_hint('exclusive_replay'))
        FieldTip(self.route_button,lambda:self.xbox_unavailable_hint('optimizer_write'))
        FieldTip(self.intensity_button,lambda:self.xbox_unavailable_hint('intensity_write'))
        FieldTip(self.diagram,lambda:tr('XInput 모드에서는 입력 수신 검사를 사용할 수 없습니다.') if (self.report or {}).get('status',{}).get('usb_mode')=='XInput' else tr('버튼·스틱·트리거 입력 시 해당 부분을 강조합니다.'))
        FieldTip(self.speaker_meter_button, lambda:tr('오디오 수신량과 마지막 햅틱 신호, 스피커 처리 카운터를 확인합니다. 신호 크기는 마지막 블록의 값이며 전체 검사 구간의 최대값이 아닙니다.'))
        FieldTip(self.measure_button,lambda:tr('XInput 모드에서는 입력 수신 검사를 사용할 수 없습니다.')
                 if (self.report or {}).get('status',{}).get('usb_mode')=='XInput' else
                 tr('5초간 PC의 입력 수신 간격을 확인합니다.'))
        self.window.update_idletasks()
        # Reserve the footer and result before allowing the illustration to expand.
        minimum_height=max(760,self.window.winfo_reqheight())
        from ui_dpi import fit_window
        fit_window(self.window,980,max(790,minimum_height),min_width=920,min_height=minimum_height,
                   position=(app.root.winfo_rootx(),app.root.winfo_rooty()),reference=app.root)
        self.window.grab_set()

    @staticmethod
    def card(parent, title, inset=14, outline='#474741'):
        box=RoundedCard(parent,background=parent.cget('bg'),surface='#151515',
                        outline=outline,inset_x=inset,inset_y=inset,radius=9)
        if title:
            tk.Label(box.content,text=title,bg='#151515',fg='#eee9df',
                     font=('맑은 고딕',12,'bold'),anchor='w').pack(fill='x',pady=(0,10))
        return box

    def draw_controller(self):
        c=self.diagram
        width,height=max(c.winfo_width(),1),max(c.winfo_height(),1)
        if not hasattr(self,'_controller_art'):
            from diagnostic_art import ControllerArt
            self._controller_art=ControllerArt(self.window)
        from diagnostic_art import active_parts
        signature=(width,height,active_parts(self.input_state))
        if getattr(self,'_controller_drawn',None)==signature:return
        self._controller_drawn=signature
        self._controller_image=self._controller_art.image(width,height,self.input_state)
        c.delete('all')
        c.create_image(width/2,height/2,image=self._controller_image)
        from diagnostic_art import active_parts
        parts=active_parts(self.input_state)
        image_width,image_height=self._controller_image.width(),self._controller_image.height()
        left,top=(width-image_width)/2,(height-image_height)/2
        for fraction,label in ((.24,'L2'),(.76,'R2')):
            x,y=left+image_width*fraction,top+max(9,image_height*.035)
            c.create_rectangle(x-17,y-9,x+17,y+9,fill='#d6ad52' if label in parts else '#151515',outline='#d6ad52')
            c.create_text(x,y,text=label,fill='#151515' if label in parts else '#d6ad52',font=('Segoe UI',9,'bold'))

    def draw_intervals(self):
        c = self.graph;c.delete('all')
        values = (self.timing or {}).get('intervals_ms', [])
        if len(values)<2:return
        step = max(1, len(values)//160)
        values = [max(values[i:i+step]) for i in range(0,len(values),step)]
        width, height = max(c.winfo_width(), 20), max(c.winfo_height(), 20)
        peak = max(max(values), .001)
        points = [coordinate for i,value in enumerate(values) for coordinate in
                  (5+i*(width-10)/(len(values)-1), height-5-value/peak*(height-10))]
        c.create_line(*points, fill='#d6ad52', width=1.5)

    def confirm_response(self, felt):
        if self.busy or self.last_test is None:return
        self.last_test['user_confirmed_response'] = felt
        self.status.set(tr('사용자 확인 · 반응 있음') if felt else tr('사용자 확인 · 반응 없음'))
        for button in self.confirm_buttons:button.configure(state='disabled')

    def xbox_mode(self):
        status = (self.report or {}).get('status', {})
        return status.get('usb_mode') == 'XInput' or getattr(self.app.studio,'xinput_active',lambda:False)()

    def xbox_unavailable_hint(self, kind):
        if kind in XBOX_UNAVAILABLE_TESTS and self.xbox_mode():
            from localization import LANGUAGE
            return ('Xbox 모드에서 지원되지 않습니다. DualSense 모드에서 사용할 수 있습니다.'
                    if LANGUAGE == 'ko' else 'Available in DualSense mode. Xbox mode does not support this operation.')
        return ''

    def available(self, kind):
        a = self.app
        if self.busy or a._closing or a._close_requested:return False
        reason = self.xbox_unavailable_hint(kind)
        if reason:
            self.status.set(reason)
            return False
        if ((kind in ('test', 'exclusive_replay', 'optimizer_preview', 'optimizer_write',
                     'intensity_write', 'signal_preview') and a.engine) or a._stopping or a.studio.busy or a.studio_settings.busy
                or getattr(a.studio_settings, 'recording', False) or blocked(a)):
            self.status.set(tr('DS5Light 오디오와 다른 장치 작업을 정지한 뒤 시도하세요.'))
            return False
        if kind not in ('audio_outputs', 'signal_preview') and not a.studio.binding.snapshot().hid_path:
            self.status.set(tr('Pico를 먼저 조회하세요.'))
            return False
        return True

    def start(self, kind, operation):
        if not self.available(kind):return
        if not self.stop_input_monitor():
            self.status.set(tr('입력 조회 종료를 기다린 뒤 다시 시도하세요.'));return
        self.busy = True
        self.preview_visible = False
        if kind == 'optimizer_preview':
            self.optimizer_result = None
        elif kind == 'signal_preview':
            self.signal_result = None
        self.cancel.clear()
        for button in self.confirm_buttons:button.configure(state='disabled')
        identity = self.app.studio.binding.snapshot()
        for button in self.buttons:button.configure(state='disabled')
        self.stop_button.configure(state='disabled' if kind in ('optimizer_write', 'intensity_write') else 'normal')
        self.status.set(tr({'timing': '입력 수신 검사 중 · 5초간 기다리세요.',
                            'speaker_meter': '오디오 재생을 유지하고 5초간 기다리세요.'}.get(kind, '진단 작업 중…')))
        def work():
            try:
                binding = self.app.studio.binding
                started = time.monotonic()
                if kind in ('audio_outputs', 'signal_preview'):
                    value = operation(None, identity)
                else:
                    value = with_selected_device(binding, identity,
                        lambda device:operation(device, identity), self.cancel)
                if kind == 'speaker_meter' and 'speaker_counters' in value:
                    start = time.monotonic()
                    checks = []
                    if value.get('usb_playback') and 'usb_audio_blocks' in value['status']:
                        for offset in (0.5, 2.5):
                            if self.cancel.wait(max(0, start + offset - time.monotonic())):
                                break
                            try:
                                checks.append(with_selected_device(binding, identity,
                                    lambda device:speaker_checkpoint(device, self.cancel.is_set), self.cancel))
                            except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
                                value.setdefault('page_errors', {})['buffer'] = str(exc)
                                break
                    try:
                        if not self.cancel.wait(max(0, start + 5 - time.monotonic())):
                            with_selected_device(binding, identity,
                                lambda device:finish_speaker_measurement(device, value,
                                    (time.monotonic() - started + 1) * 1000, self.cancel.is_set, checks), self.cancel)
                    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
                        value.setdefault('page_errors', {})['speaker_delta'] = str(exc)
                if kind in ('snapshot', 'speaker_meter','axes') and binding.snapshot() != identity:
                    raise RuntimeError('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.')
                self.results.put((kind, value, None))
            except PartialApplyError as exc:
                self.results.put((kind, None, exc))
            except Exception as exc:self.results.put((kind, None, str(exc)))
        try:start_thread(threading.Thread(target=work, name='DS5Light-device-diagnostics', daemon=True))
        except Exception as exc:self.results.put((kind,None,str(exc)))
        self.job = self.window.after(100, self.poll)

    def exclusive_replay(self):
        if not self.available('exclusive_replay'):
            return
        path = filedialog.askopenfilename(parent=self.window,
            title=tr('Studio 재생용 WAV 선택 · 스테레오는 처음 1.5초'), filetypes=[('WAV', '*.wav')])
        if not path:
            return

        controls = self.app.controls

        def operation(device, identity):
            from audio import devices
            from studio_replay import play_exclusive_on_endpoint, verified_endpoint
            from studio_settings_protocol import SettingsClient

            binding = self.app.studio.binding
            endpoint = verified_endpoint(binding, devices())
            if binding.snapshot() != identity:
                raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
            client = SettingsClient(device, cancel=lambda: (
                self.cancel.is_set() or binding.snapshot() != identity))
            play_exclusive_on_endpoint(Path(path), client, endpoint['endpoint_id'], stereo_controls=controls)
            return {}

        self.start('exclusive_replay', operation)

    def optimizer_preview(self):
        live_output = self.app.studio.rear_control_required()
        epoch = self.preview_epoch

        def operation(device, identity):
            from audio import devices
            from studio_optimizer_preview import read_route_preview
            from studio_replay import verified_endpoint
            from studio_settings_protocol import SettingsClient

            binding = self.app.studio.binding
            endpoint_verified = False
            if live_output:
                try:
                    verified_endpoint(binding, devices())
                    endpoint_verified = True
                except RuntimeError:
                    pass
            client = SettingsClient(device, cancel=self.cancel.is_set)
            preview = read_route_preview(client,
                                         live_output=live_output, endpoint_verified=endpoint_verified)
            if preview['changes'] or preview.get('live_route_verified'):
                from studio_replay import playback_snapshot
                from studio_slots import profile_matches_revision

                try:
                    usb = playback_snapshot(client)
                except (OSError, RuntimeError, ValueError):
                    usb = {}
                preview['apply_supported'] = (bool(preview['changes']) and usb.get('conditional_route_apply') and usb.get('known')
                    and not usb['active'] and profile_matches_revision(
                        {'config_token': preview['revision']}, usb.get('config_revision')))
                preview['intensity_supported'] = (usb.get('conditional_intensity_apply') and usb.get('known')
                    and not usb['active'] and usb.get('local_discard_complete') and profile_matches_revision(
                        {'config_token': preview['revision']}, usb.get('config_revision')))
            if binding.snapshot() != identity:
                raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
            return dict(preview, identity=identity, live_output=live_output, epoch=epoch)

        self.start('optimizer_preview', operation)

    def optimizer_write(self):
        if self.intensity_receipt:
            return
        receipt = self.route_receipt
        candidate = receipt or self.optimizer_result
        if not candidate or (not receipt and not candidate.get('apply_supported')):
            return
        binding = self.app.studio.binding
        if candidate['identity'] != binding.snapshot() or not self.available('optimizer_write'):
            return
        if not receipt and (candidate['live_output'] != self.app.studio.rear_control_required()
                            or candidate['epoch'] != self.preview_epoch):
            return
        if not receipt and not messagebox.askokcancel(
                tr('후보 적용'), tr('Studio에 라우팅을 적용할까요? 슬롯 저장 없이 적용하며, 이 창에서 이전 라우팅을 복구할 수 있습니다.'),
                parent=self.window):
            return
        if not receipt and self.optimizer_result is not candidate:
            return

        def operation(device, identity):
            from studio_optimizer_preview import apply_route_preview, rollback_route_apply
            from studio_settings_protocol import SettingsClient

            if candidate['identity'] != identity or binding.snapshot() != identity:
                raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
            if not receipt and candidate['live_output']:
                from audio import devices
                from studio_replay import verified_endpoint

                verified_endpoint(binding, devices())
                if binding.snapshot() != identity:
                    raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
            client = SettingsClient(device)
            if receipt:
                rollback_route_apply(client, receipt)
                return None
            return dict(apply_route_preview(client, candidate), identity=identity)

        self.start('optimizer_write', operation)

    def intensity_action_available(self):
        if self.busy or self.app.engine is not None or self.route_receipt:
            return False
        if self.intensity_receipt:
            return self.intensity_receipt['identity'] == self.app.studio.binding.snapshot()
        preview = self.optimizer_result or {}
        signal = self.signal_result or {}
        if not preview.get('intensity_supported') or signal.get('pc_gain_candidate'):
            return False
        candidate = self.studio_intensity_preview()
        return bool(candidate and candidate['proposed'] < candidate['observed'])

    def optimizer_intensity_write(self):
        if not self.intensity_action_available() or not self.available('intensity_write'):
            return
        receipt, preview, signal = self.intensity_receipt, self.optimizer_result, self.signal_result
        controls = self.app.controls
        binding = self.app.studio.binding
        identity = (receipt or preview)['identity']
        if not receipt and not messagebox.askokcancel(
                tr('Studio 강도 후보 적용'), tr('Studio 강도 후보를 적용할까요? 슬롯에는 저장하지 않습니다.'),
                parent=self.window):
            return
        if not receipt and (preview is not self.optimizer_result or signal is not self.signal_result
                            or controls != self.app.controls or not self.intensity_action_available()):
            return

        def operation(device, selected):
            from audio import devices
            from studio_optimizer_preview import apply_intensity_preview, rollback_intensity_apply
            from studio_replay import verified_endpoint
            from studio_settings_protocol import SettingsClient

            if not receipt:
                verified_endpoint(binding, devices())
            if selected != identity or binding.snapshot() != identity:
                raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
            client = SettingsClient(device)
            if receipt:
                rollback_intensity_apply(client, receipt)
                return None
            return dict(apply_intensity_preview(client, preview, signal, controls), identity=identity)

        self.start('intensity_write', operation)

    def signal_preview(self):
        if not self.available('signal_preview'):
            return
        path = filedialog.askopenfilename(parent=self.window, filetypes=[('WAV', '*.wav')])
        if not path:
            return
        selection = simpledialog.askstring(tr('WAV 분석 구간'),
            tr('시작 시간(초)을 쉼표로 구분해 최대 3개 입력하세요. 각 구간은 최대 1.5초입니다.'),
            initialvalue='0', parent=self.window)
        if selection is None:
            return
        try:
            starts = tuple(float(part) for part in selection.split(','))
            if not 1 <= len(starts) <= 3 or len(set(starts)) != len(starts) or any(
                    not math.isfinite(start) or start < 0 for start in starts):
                raise ValueError
        except ValueError:
            self.status.set(tr('서로 다른 0 이상의 시작 시간을 최대 3개 입력하세요.'))
            return
        controls = self.app.controls

        def operation(_device, _identity):
            from studio_optimizer_preview import analyze_rehearsal_windows

            return analyze_rehearsal_windows(Path(path), controls, starts)

        self.signal_context = self.current_signal_context()
        self.start('signal_preview', operation)

    def current_signal_context(self):
        app = self.app
        scope = app.scope.get()
        return (scope, app.game.get() if scope == 'process' else None,
                app.destination.get(), app.studio.binding.snapshot())

    def signal_context_matches(self):
        return self.signal_context is None or self.signal_context == self.current_signal_context()

    def matching_studio_preview(self):
        preview, signal = self.optimizer_result, self.signal_result
        if (not preview or not signal or not self.signal_context_matches()
                or signal.get('dsp_controls') != asdict(self.app.controls)
                or preview['identity'] != self.app.studio.binding.snapshot()
                or preview['live_output'] != self.app.studio.rear_control_required()):
            return None
        return preview

    def studio_intensity_preview(self):
        preview = self.matching_studio_preview()
        if preview is None:
            return None
        from studio_optimizer_preview import preview_studio_intensity

        return preview_studio_intensity(preview, self.signal_result)

    def studio_headroom_preview(self):
        preview = self.matching_studio_preview()
        if preview is None:
            return None
        from studio_optimizer_preview import compare_studio_headroom

        return compare_studio_headroom(preview, self.signal_result)

    def studio_intensity_summary(self):
        summary = ''
        headroom = self.studio_headroom_preview()
        if headroom:
            summary = '\n' + tr('포화 전 상한 추정 · 리허설 {rehearsal:.2f} / 실시간 모의 {live:.2f} (기준 {limit:.2f})').format(
                rehearsal=headroom['rehearsal']['current_upper_bound'],
                live=headroom['simulated_live']['current_upper_bound'], limit=headroom['criterion'])
        candidate = self.studio_intensity_preview()
        if not candidate:
            return summary
        if candidate['observed'] == candidate['proposed']:
            return summary + '\n' + tr('오프라인 추정 · PC 게인 후보만으로 기준 충족')
        return summary + '\n' + tr('오프라인 Studio 강도 후보 · {before}% → {after}%').format(
            before=candidate['observed'], after=candidate['proposed'])

    def pc_gain_action(self):
        if self.app.engine is not None or self.busy:
            return None, False
        if self.pc_gain_restore:
            observed, previous, _, _ = self.pc_gain_restore
            if self.app.controls == observed:
                return previous.gain, True
        result = self.signal_result or {}
        candidate = result.get('pc_gain_candidate')
        if candidate and self.signal_context_matches() and result.get('dsp_controls') == asdict(self.app.controls):
            return candidate['gain'], False
        return None, False

    def toggle_studio_tools(self):
        if self.studio_tools.winfo_manager():
            self.studio_tools.pack_forget()
            label = 'Studio 개발 진단 열기'
        else:
            self.studio_tools.pack(fill='x', after=self.studio_tools_button)
            label = 'Studio 개발 진단 닫기'
        self.studio_tools_button.configure(text=tr(label))

    def update_pc_gain_button(self):
        gain, restoring = self.pc_gain_action()
        self.pc_gain_button.configure(state='normal' if gain is not None else 'disabled',
                                      text=tr('이전 PC 게인 복구' if restoring else 'PC 게인 후보 적용'))
        if gain is None:
            self.pc_gain_button.pack_forget()
        elif not self.pc_gain_button.winfo_manager():
            self.pc_gain_button.pack(fill='x', pady=(4, 0), after=self.signal_button)

    def apply_pc_gain(self):
        gain, restoring = self.pc_gain_action()
        if gain is None or not self.available('signal_preview'):
            self.update_pc_gain_button()
            return
        previous = self.app.controls
        self.app.gain.set(gain * 100 if restoring else round(gain * 100))
        self.app.update_controls()
        if restoring:
            _, original, applied_signal, original_signal = self.pc_gain_restore
            if self.app.controls == original and applied_signal is not None and self.signal_result is applied_signal:
                self.signal_result = original_signal
            self.pc_gain_restore = None
        else:
            from studio_optimizer_preview import applied_pc_gain_signal

            original_signal = self.signal_result
            applied_signal = applied_pc_gain_signal(original_signal, previous, self.app.controls)
            if applied_signal is not None:
                self.signal_result = applied_signal
            self.pc_gain_restore = (self.app.controls, previous, applied_signal, original_signal)
        self.update_test_buttons()
        self.status.set(tr('PC 게인 복구 · {before}% → {after}%' if restoring
                           else 'PC 게인 적용 · {before}% → {after}%').format(
            before=round(previous.gain * 100), after=round(gain * 100)) + self.studio_intensity_summary())

    def invalidate_optimizer_preview(self):
        self.preview_epoch += 1
        self.optimizer_result = None
        self.update_route_button()
        if self.preview_visible:
            self.preview_visible = False
            self.status.set(tr('Studio 상태가 바뀌었습니다. 최적화 미리보기를 다시 조회하세요.'))

    def snapshot(self, measure_speaker=False):
        stats = self.app.engine.stats() if self.app.engine else None
        self.start('speaker_meter' if measure_speaker else 'snapshot',
                   lambda device, identity:collect_snapshot(device, identity, stats, self.cancel.is_set))

    def measure(self,axes=False):
        if axes and not messagebox.askokcancel(tr('스틱·트리거'),tr('2초간 손을 뗀 뒤 8초간 두 스틱을 끝까지 돌리고 트리거를 누르세요. 마지막 2초는 손을 떼세요. PC에 전달된 입력을 측정합니다.'),parent=self.window):
            return
        def operation(device, identity):
            # The XInput configuration HID has no gamepad input stream.
            from device_diagnostics import decode_status, tagged_command
            from studio_settings_protocol import SettingsClient
            status = decode_status(tagged_command(SettingsClient(device), 0x1e, 0))
            if status['usb_mode'] == 'XInput':
                raise RuntimeError(tr('XInput 설정 HID에는 입력 보고가 없습니다. DualSense 모드에서 측정하세요.'))
            result = (measure_reports(device,self.cancel,12,axes_started=lambda t:setattr(self,'axes_start',t))
                      if axes else measure_reports(device, self.cancel))
            from dataclasses import asdict
            result['device'] = asdict(identity)
            return result
        self.start('axes' if axes else 'timing', operation)

    def select_audio_output(self):
        read_only = self.app.engine is not None
        def operation(device, identity):
            from audio import devices
            from windows_audio import snapshot
            inventory = snapshot(False, include_inactive=True)
            if read_only or not identity.hid_path:
                return dict(outputs=inventory['endpoints'], identity=identity, outcome='inventory')
            try:
                rows = [r for r in devices() if r.get('maxOutputChannels', 0) >= 4
                        and r.get('endpoint_id') and not r.get('isLoopbackDevice')]
            except (OSError, RuntimeError):
                return dict(outputs=inventory['endpoints'], identity=identity, outcome='inventory')
            outcome, rows = audio_recovery_candidates(identity, rows, inventory)
            return dict(outputs=rows, identity=identity, outcome=outcome)
        self.start('audio_outputs',operation)

    def show_audio_outputs(self, value):
        rows=value['outputs'];identity=value['identity']
        outcome=value.get('outcome', 'choose')
        binding=self.app.studio.binding
        if self.cancel.is_set():
            self.status.set(tr('검사 중지됨'))
            return
        if binding.snapshot()!=identity:
            self.status.set(tr('선택한 Pico가 변경됐습니다. 다시 연결을 확인하세요.'))
            return
        if outcome == 'inventory':
            self.status.set(tr('Windows 오디오 출력 목록을 열었습니다.'))
            dialog = tk.Toplevel(self.window)
            dialog.title(tr('Windows 오디오 출력'))
            dialog.transient(self.window)
            tk.Label(dialog, text=tr('Windows 장치 정보입니다. 출력 장치 설정은 변경하지 않습니다.'),
                     wraplength=550, justify='left').pack(fill='x', padx=12, pady=8)
            frame = ttk.Frame(dialog)
            frame.pack(fill='both', expand=True, padx=12)
            output_list = tk.Listbox(frame, width=70, height=min(10, max(1, len(rows))))
            output_list.pack(side='left', fill='both', expand=True)
            scroll = ttk.Scrollbar(frame, command=output_list.yview)
            scroll.pack(side='right', fill='y')
            output_list.configure(yscrollcommand=scroll.set)
            for row in rows:
                state = {1: '활성', 2: '비활성', 4: '장치 없음', 8: '연결 해제'}.get(row.get('state'), '미확인')
                channels = str(row['mix_channels']) if row.get('mix_channels') else '—'
                output_list.insert('end', f"{row.get('name') or row['id']} · {tr(state)} · {channels} ch")
            if not rows:
                output_list.insert('end', tr('조회된 Windows 오디오 출력이 없습니다.'))
            ttk.Button(dialog, text=tr('Windows 소리 설정'),
                       command=lambda:os.startfile('ms-settings:sound')).pack(pady=12)
            return

        def reconnect(row):
            if self.app.engine is not None:
                self.status.set(tr('DS5Light 오디오와 다른 장치 작업을 정지한 뒤 시도하세요.'))
                return
            if binding.confirm_output(row, allow_container_mismatch=True, expected_identity=identity):
                self.app.use_recovered_pico_output(row)
                self.status.set(tr('Pico 4채널 출력을 다시 연결했습니다. 왼쪽·오른쪽 햅틱 시험으로 확인하세요.'))
            else:
                self.status.set(tr('장치 연결 확인 실패 · 상태를 다시 조회하세요.'))
        if outcome=='matched':
            reconnect(rows[0])
            return
        if not rows:
            self.status.set(tr({
                'disabled': 'Pico 오디오 출력이 비활성화되어 있습니다. Windows 소리 설정에서 활성화한 뒤 다시 시도하세요.',
                'channels': 'Pico 오디오가 4채널 미만으로 구성되어 있습니다. Windows 스피커 구성을 4채널로 설정하세요.',
                'missing': 'Windows에서 Pico 오디오 출력을 찾지 못했습니다. Pico USB를 다시 연결하고 상태를 새로 고침하세요.',
                'unavailable': 'Windows 오디오 장치 상태를 읽지 못했습니다. 상태를 새로 고침하고 다시 시도하세요.',
            }.get(outcome, '4채널 출력 장치가 없습니다. Pico 오디오 장치 활성화와 Windows 스피커 구성을 확인하세요.')))
            return
        self.status.set(tr('Pico 오디오 출력을 하나로 확인할 수 없습니다. 아래 목록에서 확인하세요.'))
        dialog=tk.Toplevel(self.window);dialog.title(tr('Pico 오디오 출력 연결'))
        dialog.transient(self.window);dialog.configure(bg='#151515');dialog.grab_set()
        tk.Label(dialog,text=tr('선택한 Pico에 해당하는 4채널 출력을 선택하세요. 다른 컨트롤러나 서라운드 스피커를 선택하지 마세요. 연결 확인만 하며 시험음은 재생하지 않습니다.'),wraplength=480,justify='left',bg='#151515',fg='#eee9df').pack(padx=16,pady=12)
        labels=[f"{r['name']} · {r['endpoint_id']}" for r in rows]
        selected=tk.StringVar(value='')
        box=ttk.Combobox(dialog,textvariable=selected,values=labels,state='readonly',width=65)
        box.pack(padx=16,pady=8)
        def confirm():
            if selected.get() not in labels:return
            if binding.snapshot()!=identity:
                self.status.set(tr('선택한 Pico가 변경됐습니다. 다시 연결을 확인하세요.'));dialog.destroy();return
            row=rows[labels.index(selected.get())]
            reconnect(row)
            dialog.destroy()
        ttk.Button(dialog,text=tr('선택한 Pico의 출력으로 연결 확인'),command=confirm).pack(padx=16,pady=12)

    def test(self, kind):
        rumble_mode = self.rumble_choice.current() if kind.startswith('rumble_') else 0
        def operation(device, identity):
            row = None
            if kind.startswith('haptic_') or kind == 'speaker':
                from audio import devices
                binding=self.app.studio.binding
                row=binding.output(devices())
                current=binding.snapshot()
                if current.hid_path!=identity.hid_path or current.serial!=identity.serial:
                    raise RuntimeError(tr('선택한 Pico가 변경됐습니다. 상태를 다시 조회하세요.'))
                identity=current
            return run_output_test(device, kind, self.cancel, self.app.studio.binding, identity, row, rumble_mode)
        self.start('test', operation)

    def poll(self):
        self.job = None
        if getattr(self,'axes_start',None) is not None:
            elapsed=time.monotonic()-self.axes_start
            self.status.set(tr('스틱과 트리거에서 손을 떼세요.' if elapsed<2 or elapsed>=10 else
                               '두 스틱을 끝까지 돌리고 L2·R2를 끝까지 누르세요.'))
        try:kind, value, error = self.results.get_nowait()
        except queue.Empty:
            self.job = self.window.after(100, self.poll)
            return
        if kind == 'speaker_meter' and value and not self.cancel.is_set():
            failure = value.get('page_errors', {}).get('speaker_delta')
            if failure:
                error = ROUTE_CHANGED if failure == ROUTE_CHANGED else '상태 조회 실패'
        from product_status import timestamp
        measured=timestamp()
        self.measurements=getattr(self,'measurements',[])[-63:]+[
            dict(operation=kind,observed_utc=measured,failed=bool(error))]
        self.axes_start=None
        self.busy = False
        for button in self.buttons:button.configure(state='normal')
        self.stop_button.configure(state='disabled')
        if error:
            if kind in ('optimizer_write', 'intensity_write'):
                self.optimizer_result = None
                if isinstance(error, PartialApplyError):
                    if kind == 'optimizer_write':
                        self.route_receipt = None
                    else:
                        self.intensity_receipt = None
            error = str(error)
            self.last_test=None
            self.status.set(tr(error))
            if kind in ('snapshot', 'speaker_meter'):self.show(dict(diagnostic_error=error))
            self.test_results.append(dict(operation=kind,completed=False,error=error,measured_utc=measured))
            self.test_results=self.test_results[-64:]
        elif kind == 'intensity_write':
            self.optimizer_result = None
            self.intensity_receipt = value
            self.status.set(tr('이전 Studio 강도 복구 및 확인 완료' if value is None else 'Studio 강도 적용 및 확인 완료'))
        elif kind == 'optimizer_write':
            self.optimizer_result = None
            verified_route = self.route_receipt['before'] if value is None else value['applied']
            if (self.report or {}).get('status'):
                self.report['status']['auto_haptics'] = verified_route['auto_haptics_enable']
            self.route_receipt = value
            self.status.set(tr('이전 라우팅 복구 및 확인 완료' if value is None else '후보 라우팅 적용 및 확인 완료'))
        else:
            if value is None:value={}
            if kind in ('snapshot', 'speaker_meter'):self.report = value
            elif kind in ('timing','axes'):self.timing = value
            if kind=='audio_outputs':self.show_audio_outputs(value)
            else:self.show(value)
            if kind == 'test':
                self.confirm_prompt.set(tr('왼쪽 2회와 오른쪽 3회가 모두 들렸나요?') if value.get('test')=='speaker' else tr('실제 반응이 있었나요?'))
                self.last_test = value if value.get('completed') else None
                if value.get('blocked_reason'):
                    self.test_results.append(value)
                    self.test_results=self.test_results[-64:]
                if self.last_test is not None:
                    self.test_results.append(value)
                    self.test_results = self.test_results[-64:]
                    for button in self.confirm_buttons:button.configure(state='normal')
                self.draw_controller()
                title = tr(TEST_NAMES.get(value.get('test'), ''))
                if 'rumble_mode' in value:
                    mode = tr('클래식' if value['rumble_mode'] == 'classic' else '개선형')
                    title += f" · {mode} · {value['rumble_strength']}/255"
                self.status.set(title + ' · ' + tr('전송 요청 완료 · 실제 반응을 확인하세요.')
                                if self.last_test else tr(value.get('blocked_reason', '시험 중지됨')))
            elif kind == 'optimizer_preview':
                labels = {
                    'auto_haptics_enable': ('오디오햅틱 모드', ('Off', 'Mix', 'Replace')),
                    'ah_dsp_source': ('DSP 입력', ('앞 채널(Front) · CH0–1', '뒤 채널(Rear) · CH2–3')),
                    'auto_mute_replace': ('Replace 스피커 자동 음소거', ('끔', '켬')),
                }
                lines = [tr(value['reason'])]
                observed = value.get('observed', {})
                for field, current in observed.items():
                    name, descriptions = labels[field]
                    line = f'{tr(name)}  {tr(descriptions[current])}'
                    if field in value['changes']:
                        _, candidate = value['changes'][field]
                        line += f' → {tr(descriptions[candidate])}'
                    lines.append(line)
                    reason = value.get('field_reasons', {}).get(field)
                    if reason and reason != value['reason']:
                        lines.append(tr(reason))
                if (self.app.studio.binding.snapshot() != value['identity']
                        or self.app.studio.rear_control_required() != value['live_output']
                        or self.preview_epoch != value['epoch']):
                    self.status.set(tr('Studio 상태가 바뀌었습니다. 최적화 미리보기를 다시 조회하세요.'))
                else:
                    self.preview_visible = True
                    self.optimizer_result = value
                    self.status.set('\n'.join(lines) + self.studio_intensity_summary())
            elif kind == 'signal_preview':
                if self.cancel.is_set():
                    self.status.set(tr('검사 중지됨'))
                else:
                    self.signal_result = value
                    current, bypass = value['current'], value['bypass']
                    summary = (tr('WAV 리허설 후면 PCM 피크 · 현재 DSP / 바이패스') +
                               f"  {current['rear_peak']} / {bypass['rear_peak']}")
                    live_pcm = value.get('live_pcm')
                    if live_pcm is not None:
                        summary += '\n' + tr('실시간 출력 모의 · 후면 PCM 피크 {peak}').format(
                            peak=live_pcm['rear_peak'])
                    source = value.get('source')
                    if value.get('windows'):
                        summary += '\n' + tr('WAV 구간 {count}개 비교').format(count=len(value['windows']))
                    if source and source['first_frame']:
                        summary += '\n' + tr('WAV 구간 시작 {seconds:g}초').format(
                            seconds=source['first_frame'] / source['sample_rate'])
                    candidate = value.get('pc_gain_candidate')
                    if candidate:
                        summary += '\n' + tr('오프라인 PC 게인 후보 {gain}% · PCM 상한 프레임 {before} → {after}').format(
                            gain=round(candidate['gain'] * 100), before=current['rear_ceiling_frames'],
                            after=candidate['rear_ceiling_frames'])
                    elif value.get('rejected_pc_gain_trial'):
                        summary += '\n' + tr('공통 PC 게인 후보가 선택 구간의 검증을 통과하지 못했습니다.')
                    self.status.set(summary + self.studio_intensity_summary())
            elif kind == 'exclusive_replay':
                self.status.set(tr('Studio WAV 전송 완료'))
            elif kind in ('timing','axes'):
                if 'axes' in value:self.show_axes(value['axes'])
                self.status.set(tr('입력 수신 검사 완료') if not value.get('cancelled') else tr('검사 중지됨'))
            elif kind == 'speaker_meter' and 'speaker_delta' in value:
                counts = value['speaker_delta']
                labels = ('PCM 폐기', '인코딩 실패', '버퍼 부족', '만료')
                keys = ('pcm_dropped', 'encode_failed', 'underrun', 'stale')
                self.status.set(tr('5초 증가량') + ' · ' + ' / '.join(
                    f'{tr(label)} {counts[key]}' for label, key in zip(labels, keys)))
            elif kind != 'audio_outputs':
                self.status.set(tr('검사 중지됨') if self.cancel.is_set() else
                                tr('상태 조회 실패') if value.get('diagnostic_error') else
                                connection_summary(value) if value.get('windows_output') else
                                tr('일부 진단 정보를 읽지 못했습니다. 진단 로그를 확인하세요.') if value.get('page_errors') else
                                tr('상태 조회 완료'))
        self.update_test_buttons()
        if self.closing:self.close()
        else:self.start_input_monitor()

    def show_axes(self, axes):
        lines=[tr('PC 입력 기준 · 중심 이탈, 흔들림, 복귀 오차는 0~255 축 단위입니다.')]
        if not axes:lines.append(tr('입력 표본 부족 · 다시 검사하세요.'))
        for label in ('L','R') if axes else ():
            row=axes[label]
            error=row['radial_error']
            lines.append(f"\n{label}   "+tr('중심 이탈 / 흔들림 / 복귀 오차')+
                         f"   {row['center']:.2f} / {row['jitter']:.2f} / {row['return_offset']:.2f}")
            lines.append(tr('최대 반경 / 원형도 오차')+f"   {row['peak']:.1f}% / "+
                         (f"{error:.1f}%" if error is not None else tr('회전 부족')+f" ({row['coverage']}/36)"))
            lines.append(label+'2   '+' – '.join(map(str,axes[label+'2'])))
        messagebox.showinfo(tr('스틱·트리거'),'\n'.join(lines),parent=self.window)

    def update_test_buttons(self):
        status = (self.report or {}).get('status', {})
        has_hid = bool(self.app.studio.binding.snapshot().hid_path)
        allowed = (has_hid and not self.busy and self.app.engine is None and status.get('ready')
                   and status.get('auto_haptics')==0 and not status.get('audio_processing'))
        for button in self.output_buttons:
            button.configure(state='normal' if allowed else 'disabled')
        comparison = status.get('rumble_comparison', False)
        if not comparison:
            self.rumble_choice.current(0)
        self.rumble_choice.configure(state='readonly' if allowed and comparison else 'disabled')
        self.exclusive_button.configure(
            state='normal' if has_hid and not self.busy and self.app.engine is None
            and status.get('ready') and status.get('auto_haptics') == 2
            and status.get('usb_playback_diagnostics') and not self.xbox_mode() else 'disabled')
        self.preview_button.configure(state='normal' if has_hid and not self.busy else 'disabled')
        self.update_route_button()
        self.update_pc_gain_button()
        self.snapshot_button.configure(state='normal' if has_hid and not self.busy else 'disabled')
        self.speaker_meter_button.configure(state='normal' if has_hid and not self.busy
                                            and status.get('ready') and status.get('speaker_diagnostics') else 'disabled')
        for button in (self.measure_button,self.axes_button):
            button.configure(state='disabled' if self.busy or not has_hid or self.xbox_mode() else 'normal')

    def update_route_button(self):
        candidate = self.route_receipt or self.optimizer_result or {}
        enabled = (not self.busy and self.app.engine is None and not self.intensity_receipt
                   and not self.xbox_mode()
                   and (self.route_receipt or candidate.get('apply_supported'))
                   and candidate.get('identity') == self.app.studio.binding.snapshot())
        self.route_button.configure(state='normal' if enabled else 'disabled',
                                    text=tr('이전 라우팅 복구' if self.route_receipt else '후보 적용'))
        self.intensity_button.configure(state='normal' if not self.xbox_mode() and self.intensity_action_available() else 'disabled',
            text=tr('이전 Studio 강도 복구' if self.intensity_receipt else 'Studio 강도 후보 적용'))

    def show(self, value):
        status = value.get('status')
        if status:
            from device_diagnostics import speaker_reasons
            reasons=speaker_reasons(status,value.get('speaker_settings') or {})
            self.audio_hint.set((' · '.join(tr(r) for r in reasons)+'\n' if reasons else '')+
                                tr(audio_signal_guidance(value)) +
                                ('\n' + tr(value['buffer_hint']) if value.get('buffer_hint') else ''))
            mode = {0:tr('끔'),1:'Mix',2:'Replace'}.get(status.get('auto_haptics'), tr('미확인'))
            route = {'speaker': '스피커', 'headset': '헤드셋'}.get(status.get('output_route'))
            self.identity_text.set('DualSense · '+tr('연결됨' if status.get('connected') else '연결 해제')+
                                   '    |    '+str(status.get('usb_mode',''))+' · '+tr('오디오햅틱')+' '+mode+
                                   ('    |    '+tr(route) if route else ''))
            connected = tr('연결됨') if status.get('connected') else tr('연결 해제')
            stream = tr('사용 중') if status.get('audio_stream') else tr('사용 안 함')
            errors = value.get('transport',{}).get('send_error')
            self.state_text.set(tr('무선 연결')+'  '+connected+'\n'+tr('Pico 오디오 스트림')+'  '+stream+
                                '\n'+tr('전송 오류 · 누적')+'  '+(str(errors) if errors is not None else '—'))
            for var,text in zip(self.state_values,(connected,stream,str(errors) if errors is not None else '—')):var.set(text)
            self.update_test_buttons()
            self.start_input_monitor()
        if 'reports' in value:
            self.timing = value
            prefix = tr('검사 중지됨') if value.get('cancelled') else tr('측정 완료 · 입력 수신 확인') if value.get('reports') else tr('입력이 수신되지 않았습니다.')
            def number(key, suffix):
                return f"{value[key]:.1f} {suffix}" if value.get(key) is not None else '—'
            self.timing_text.set(prefix)
            for var,text in zip(self.metric_values,(number('hz','Hz'),number('max_ms','ms'))):var.set(text)
            self.draw_intervals()
        if value.get('diagnostic_error'):
            self.audio_hint.set(tr(audio_signal_guidance(value)))
            self.stop_input_monitor()
            self.state_text.set(tr('상태 조회 실패')+'\n'+tr(value['diagnostic_error']))
            self.identity_text.set(tr('상태 조회 실패'))
            for var in self.state_values:var.set(tr('미확인'))
            self.report=dict(value,status={})
            self.update_test_buttons()

    @staticmethod
    def json_value(value):
        if isinstance(value, bytes):return value.hex()
        raise TypeError(type(value).__name__)

    def export(self):
        if self.busy:return
        if (self.report is None and self.timing is None and not self.test_results
                and self.optimizer_result is None and self.signal_result is None):
            self.status.set(tr('상태 조회 또는 시험을 먼저 실행하세요.'))
            return
        path = filedialog.asksaveasfilename(parent=self.window, defaultextension='.json',
                    initialfile='ds5light-device-diagnostics.json', filetypes=[('JSON', '*.json')])
        if not path:return
        preview = self.optimizer_result
        live_output = self.app.studio.rear_control_required()
        if preview is not None and (self.app.studio.binding.snapshot() != preview['identity']
                                    or live_output != preview['live_output']):
            self.invalidate_optimizer_preview()
            preview = None
        def shareable(report):
            if report is None or 'device' not in report:return report
            identity=report['device']
            return dict(report,device={key:identity[key] for key in
                ('edge_serial_present','require_output_identity','expected_edge_serial') if key in identity})
        try:
            from studio_optimizer_preview import describe_haptics_profile

            engine = self.app.engine
            profile = describe_haptics_profile(
                self.app.controls, engine.controls if engine is not None else None,
                live_output=live_output, preview=preview)
            profile['pc']['configured_controls'] = asdict(self.app.configured_controls())
            report = dict(snapshot=shareable(self.report), input_timing=shareable(self.timing),
                          output_tests=self.test_results, haptics_profile=profile)
            if self.signal_result is not None:
                signal = dict(self.signal_result)
                if 'dsp_controls' in signal:
                    signal['matches_current_pc_controls'] = signal['dsp_controls'] == asdict(self.app.controls)
                report['optimizer_signal'] = signal
            if preview is not None:
                report['optimizer_preview'] = {
                    key: preview[key] for key in ('reason', 'observed', 'changes', 'field_reasons',
                                                  'live_output', 'studio_dsp_baseline', 'studio_output_gain') if key in preview
                }
                report['optimizer_preview']['profile_revision_verified'] = bool(preview.get('revision'))
                report['optimizer_preview']['conditional_apply_ready_at_preview'] = bool(preview.get('apply_supported'))
                headroom = self.studio_headroom_preview()
                if headroom:
                    report['optimizer_preview']['studio_headroom_comparison'] = headroom
                candidate = self.studio_intensity_preview()
                if candidate:
                    key = ('studio_intensity_candidate' if candidate['proposed'] != candidate['observed']
                           else 'studio_pc_gain_only_estimate')
                    report['optimizer_preview'][key] = candidate
            from app_version import APP_VERSION,BUILD_ID
            from product_status import redact,timestamp,output,connection
            report['measurements']=self.measurements
            report['app']=dict(version=APP_VERSION,build=BUILD_ID,exported_utc=timestamp())
            editor=getattr(self.app,'studio_settings',None)
            report['last_save']=getattr(editor,'last_save_event',None)
            report['last_link_event']=getattr(self.app,'last_link_event',None)
            report['last_link_loss']=getattr(self.app,'last_link_loss',None)
            report['last_link_recovery']=getattr(self.app,'last_link_recovery',None)
            report['connection']=connection(self.app)
            active=output(engine)
            if active:
                report['active_output']=dict(route='rear_exclusive' if engine.studio_live else 'shared',
                    gain=active[0],limited=active[1],filter_enabled=active[2])
            report=redact(report)
            Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=2, default=self.json_value),
                                  encoding='utf-8')
            self.preview_visible = False
            self.status.set(tr('진단 파일 저장 완료 · 장치 식별 필드 제외'))
        except (OSError, TypeError) as exc:self.status.set(str(exc))

    def start_input_monitor(self):
        state=(self.report or {}).get('status',{})
        if self.busy or self.closing or self.input_monitor or not state.get('ready'):return
        if state.get('usb_mode')=='XInput':return
        identity=self.app.studio.binding.snapshot()
        if not identity.hid_path:return
        from studio_macro_tools import LiveMonitor
        self.input_identity=identity
        self.input_monitor=LiveMonitor(identity.hid_path,diagnostics=False)
        self.input_last_received=time.monotonic()
        self.input_monitor.start()
        self.input_job=self.window.after(80,self.poll_input)

    def stop_input_monitor(self,*,wait=True):
        if self.input_job:
            self.window.after_cancel(self.input_job);self.input_job=None
        monitor=self.input_monitor
        if monitor:
            monitor.stop.set()
            if wait and monitor.thread:
                monitor.thread.join(timeout=.2)
                if monitor.thread.is_alive():return False
        self.input_monitor=None
        self.input_state=None
        return True

    def poll_input(self):
        self.input_job=None
        monitor=self.input_monitor
        if not monitor:return
        if self.app.studio.binding.snapshot()!=self.input_identity:
            self.input_failed(tr('장치가 변경되었습니다. 상태를 새로 고침하세요.'));return
        try:
            value=monitor.results.get_nowait()
            if value.get('error'):
                self.input_failed(tr(value['error']));return
            if value.get('received_at') is not None:self.input_last_received=value['received_at']
            self.input_state=value.get('input')
            self.draw_controller()
        except queue.Empty:pass
        if time.monotonic()-self.input_last_received>.5:
            self.input_failed(tr('입력 수신 중단 · 상태를 새로 고침하세요.'));return
        self.input_job=self.window.after(80,self.poll_input)

    def input_failed(self,message):
        self.status.set(message)
        self.show(dict(diagnostic_error=message))
        self.input_state=None
        self.draw_controller()

    def close(self,*,force=False):
        if self.close_job:
            self.window.after_cancel(self.close_job);self.close_job=None
        self.cancel.set()
        self.closing = True
        if not self.stop_input_monitor(wait=not force):
            self.close_job=self.window.after(100,self.close);return
        if self.busy and not force:
            self.status.set(tr('시험 종료와 장치 정리를 기다리는 중…'))
            return
        if self.job:self.window.after_cancel(self.job)
        self.window.grab_release()
        self.window.destroy()
        self.app.device_diagnostics = None


def diagnostic_identity(app):
    identity = app.studio.binding.snapshot()
    return identity.hid_path, identity.serial


def update_diagnostics_button(app):
    button = getattr(app, 'device_diagnostics_button', None)
    if button is None or not button.winfo_exists():return
    support = getattr(app, '_diagnostics_support', None)
    same = support is not None and support['identity']==diagnostic_identity(app)
    pending = getattr(app, '_diagnostics_probe', False)
    disabled = pending or (same and support['supported'] is not True and bool(diagnostic_identity(app)[0]))
    state = 'disabled' if disabled else 'normal'
    if str(button.cget('state'))!=state:button.configure(state=state)
    app.device_diagnostics_hint = (tr('진단 지원 확인 중…') if pending else
        support['hint'] if same else tr('지원 펌웨어에서 장치 상태와 짧은 출력 시험을 확인합니다.'))


def open_diagnostics(app):
    current = getattr(app, 'device_diagnostics', None)
    if current is not None:
        current.window.lift()
        return
    if getattr(app, '_diagnostics_probe', False):return
    if app._closing or app._close_requested or app._stopping or app.studio.busy or app.studio_settings.busy or blocked(app):
        app.status.set(tr('다른 장치 작업이 끝난 뒤 시도하세요.'))
        return
    identity = app.studio.binding.snapshot()
    if not identity.hid_path:
        app.device_diagnostics = DeviceDiagnosticsDialog(app)
        app.device_diagnostics.select_audio_output()
        return
    from device_diagnostics import probe_support, DiagnosticsUnsupported
    app._diagnostics_probe = True
    update_diagnostics_button(app)
    results = queue.SimpleQueue()
    cancel = threading.Event()
    deadline = time.monotonic()+5
    def work():
        try:
            value = with_selected_device(app.studio.binding, identity,
                lambda device:probe_support(device,cancel.is_set),cancel)
            results.put((True,value,None))
        except DiagnosticsUnsupported as exc:results.put((False,None,str(exc)))
        except Exception as exc:results.put((None,None,str(exc)))
    def finish():
        if app._closing or app._close_requested:
            cancel.set();app._diagnostics_probe=False;return
        try:supported,value,error = results.get_nowait()
        except queue.Empty:
            if time.monotonic()<deadline:
                app.root.after(60,finish);return
            cancel.set();supported,value,error=None,None,tr('진단 지원 조회 시간 초과')
        app._diagnostics_probe=False
        if app.studio.binding.snapshot()!=identity:
            update_diagnostics_button(app);return
        if supported is True:
            app._diagnostics_support=dict(identity=diagnostic_identity(app),supported=True,
                hint=tr('장치 진단 시험 열기'))
            app.device_diagnostics = DeviceDiagnosticsDialog(app)
            from dataclasses import asdict
            app.device_diagnostics.report=dict(status=value,device=asdict(identity))
            app.device_diagnostics.show(app.device_diagnostics.report)
        else:
            hint = (tr('현재 펌웨어는 장치 진단을 지원하지 않습니다. 지원 펌웨어 적용 후 장치 목록을 새로 고침하세요.')
                    if supported is False else tr('진단 지원 확인 실패 · 장치 목록을 새로 고침한 뒤 다시 시도하세요.'))
            app._diagnostics_support=dict(identity=diagnostic_identity(app),supported=supported,hint=hint)
            app.status.set(hint+' '+tr(error or ''))
        update_diagnostics_button(app)
    try:start_thread(threading.Thread(target=work,name='DS5Light-diagnostics-support',daemon=True))
    except Exception as exc:results.put((None,None,str(exc)))
    app.root.after(60,finish)
