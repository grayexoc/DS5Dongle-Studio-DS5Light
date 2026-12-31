from thread_start import start_thread
from studio_i18n import text as _ui_tr
import os

os.environ.setdefault('OPENBLAS_NUM_THREADS','1')

os.environ.setdefault('OMP_NUM_THREADS','1')

import threading

import time

import json

import sys

import ctypes

import queue
from copy import copy

import random

import tkinter as tk

import tkinter.font as tkfont

from tkinter import ttk

from studio_dialogs import messagebox, simpledialog, confirm_hid_shutdown

from pathlib import Path

from dataclasses import asdict, replace

from audio import Engine, InstanceLock, AlreadyRunning, devices

from core import (Controls, HAPTIC_GAIN_MAX, MIX_FILTER_RECOMMENDED,
                  REPLACE_FILTER_RECOMMENDED, load_signal_filters)
from channel_policy import candidates as capture_candidates
from app_version import APP_VERSION, BUILD_ID
import product_status

from process_audio import ProcessSampler

from process_filter import is_excluded_process

from presets import PresetStore, SLOT_COUNT, match_game

from preferences import PreferenceStore

from studio_panel import StudioPanel

from studio_settings_ui import FieldTip, StudioSettings, ui_text
from studio_help import AUDIO_HAPTIC_VOLUME_HINT

from localization import tr, LANGUAGE, save_language, canonical_device, display_device

from ui_controls import Switch, circle_image, RadioChoice, CircleCheck, SectionTitle, AutoScrollbar, install_combobox_selection_cleanup

from mute_shortcut import MuteShortcut, KEYS, MODIFIERS, binding_label, validate_binding

from ui_controls import GlobalCaptureOverlay, RoundedCard, DiagnosticCanvas, draw_ui_symbol
from ui_dpi import enable_dpi_awareness,install_dpi,fit_window,px,watch_scale,scale_styles

from battery_status import BatteryMonitor

from battery_logo import BatteryLogo, HoverHint

from controller_presence import ControllerPresence,IdleControllerPresence

from studio_profile_watch import ProfileWatch

from run_intent import RunIntent

from studio_power import StudioPower,blocked as power_blocked
from device_diagnostics_ui import open_diagnostics, update_diagnostics_button



BG='#0b0b0c'; CARD='#151515'; FG='#f2f0e9'; MUTED='#a7a297'; BORDER='#303030'; ACCENT='#d6ad52'; DISABLED='#969187'

SPACE=8; SPACE_LG=12; PAGE_MARGIN_X=18; PAGE_MARGIN_Y=12; CARD_INSET_X=20; CARD_INSET_Y=20

AUTO=_ui_tr('자동 선택')

CHANNELS={_ui_tr('자동'):0,_ui_tr('2채널 (스테레오)'):2,_ui_tr('5.1채널 (홈시어터)'):6,_ui_tr('7.1채널 (서라운드)'):8}

LIMITERS={_ui_tr('초과분 자르기'):'hard',_ui_tr('부드러운 제한'):'soft'}

PROCESS_SORTS={_ui_tr('최근 실행'):'recent',_ui_tr('CPU 사용률'):'cpu',_ui_tr('오디오 출력'):'audio',_ui_tr('프로세스'):'name'}

AUDIO_STATES={'playing':_ui_tr('출력 중'),'active':_ui_tr('세션 활성'),'inactive':'·','unknown':_ui_tr('확인 불가')}



def apply_windows_titlebar_theme(root):

    """Apply the app's dark palette to the top-level DWM window, not Tk's child HWND."""

    if os.name != 'nt': return

    try:

        user32=ctypes.WinDLL('user32',use_last_error=True)

        user32.GetAncestor.argtypes=[ctypes.c_void_p,ctypes.c_uint]

        user32.GetAncestor.restype=ctypes.c_void_p

        child=ctypes.c_void_p(root.winfo_id())

        hwnd=user32.GetAncestor(child,2) or child

        # The caption icon is set through Tk; NULL would restore the class icon.

        dwm=ctypes.WinDLL('dwmapi',use_last_error=True)

        setter=dwm.DwmSetWindowAttribute

        setter.argtypes=[ctypes.c_void_p,ctypes.c_uint,ctypes.c_void_p,ctypes.c_uint]

        setter.restype=ctypes.c_long

        dark=ctypes.c_int(1)

        for attribute in (20,19):

            result=setter(hwnd,attribute,ctypes.byref(dark),ctypes.sizeof(dark))

            if result==0: break

        def colorref(hex_color):

            value=int(hex_color.lstrip('#'),16)

            red,green,blue=(value>>16)&255,(value>>8)&255,value&255

            return ctypes.c_int(red|(green<<8)|(blue<<16))

        for attribute,value in ((35,colorref(BG)),(36,colorref(FG))):

            setter(hwnd,attribute,ctypes.byref(value),ctypes.sizeof(value))

        # DWMWA_COLOR_NONE suppresses the native frame stroke on Windows 11.

        # Older systems retain their caption behavior, with a matching dark edge.

        no_border=ctypes.c_uint(0xfffffffe)

        if setter(hwnd,34,ctypes.byref(no_border),ctypes.sizeof(no_border))!=0:

            edge=colorref(BG)

            setter(hwnd,34,ctypes.byref(edge),ctypes.sizeof(edge))

        # Leave native caption painting and geometry entirely to Windows.

        # Never subclass the wrapper, draw into its DC, or change thread DPI.

    except Exception:

        pass



def draw_open_top_round_box(canvas,left,top,right,bottom,radius,fill,outline,tag):

    """Draw rounded upper corners and side strokes, leaving the bottom open."""

    radius=min(radius,(right-left)/2,(bottom-top)/2)

    options=dict(tags=(tag,))

    canvas.create_rectangle(left,top+radius,right,bottom,fill=fill,outline='',**options)

    canvas.create_rectangle(left+radius,top,right-radius,top+radius,fill=fill,outline='',**options)

    for x,start in ((left,90),(right-2*radius,0)):

        canvas.create_arc(x,top,x+2*radius,top+2*radius,start=start,extent=90,

                          style='pieslice',fill=fill,outline='',**options)

        canvas.create_arc(x,top,x+2*radius,top+2*radius,start=start,extent=90,

                          style='arc',outline=outline,width=1,**options)

    canvas.create_line(left+radius,top,right-radius,top,fill=outline,width=1,**options)

    canvas.create_line(left,top+radius,left,bottom,fill=outline,width=1,**options)

    canvas.create_line(right,top+radius,right,bottom,fill=outline,width=1,**options)



class PageOutline(tk.Canvas):

    """Borderless page host retaining consistent spacing around section cards."""

    def __init__(self,parent):

        super().__init__(parent,bg=BG,highlightthickness=0,borderwidth=0,takefocus=0)

        self.content=tk.Frame(self,bg=BG,highlightbackground=BORDER,highlightcolor=BORDER,

                              highlightthickness=0,borderwidth=0,takefocus=0)

        self._body=self.create_window(0,0,anchor='nw',window=self.content)

        self.bind('<Configure>',self._resize)

    def _resize(self,event):

        self.itemconfigure(self._body,width=max(1,event.width),height=max(1,event.height))

        self.delete('outline')



class TabStrip(tk.Canvas):

    """Rectangular tabs sharing the PC filter preset palette."""

    def __init__(self,parent,labels,on_select):

        super().__init__(parent,height=44,bg=BG,highlightthickness=0,borderwidth=0,cursor='hand2',takefocus=1)

        self.labels=list(labels);self.icons=('waveform','gear','sliders'); self.on_select=on_select; self.selected=0; self.hover=-1

        self.style=ttk.Style(parent)

        self.font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=12,weight='bold')

        self._measure_tabs()

        self.bind('<Configure>',lambda _event:self.draw())

        self.bind('<Motion>',self._motion); self.bind('<Leave>',self._leave); self.bind('<Button-1>',self._click)
        self.bind('<FocusIn>',lambda _event:self.draw());self.bind('<FocusOut>',lambda _event:self.draw())
        self.bind('<Left>',lambda _event:self._select_from_keyboard((self.selected-1)%len(self.labels)))
        self.bind('<Right>',lambda _event:self._select_from_keyboard((self.selected+1)%len(self.labels)))
        self.bind('<Home>',lambda _event:self._select_from_keyboard(0))
        self.bind('<End>',lambda _event:self._select_from_keyboard(len(self.labels)-1))

        watch_scale(self,self._scale_tabs)
        self.draw()

    def _measure_tabs(self):
        self.icon_widths=[px(self,18) if icon in ('waveform','gear','sliders') else self.font.measure(icon) for icon in self.icons]

        self.tab_padding=max(px(self,8),round((px(self,41)-self.font.metrics('linespace'))/2))

        self.tab_widths=[self.font.measure(label)+self.icon_widths[i]+px(self,8)+2*self.tab_padding for i,label in enumerate(self.labels)]

        self.label_tracking=[0.0]*len(self.labels)

        if LANGUAGE=='ko' and len(self.labels)>=2:

            # Use Settings/Diagnostics as the base, with extra room for Studio.

            shared_width=self.tab_widths[1]

            self.tab_widths=[shared_width]*len(self.labels)

            if len(self.labels)>=3:

                self.tab_widths[2]+=px(self,12)

            for i,label in enumerate(self.labels):

                if i==1: continue

                label_room=self.tab_widths[i]-self.icon_widths[i]-px(self,8)-2*self.tab_padding

                text_width=sum(self.font.measure(ch) for ch in label)

                self.label_tracking[i]=(label_room-text_width)/max(1,len(label)-1)

        if LANGUAGE=='en' and len(self.labels)>=2:
            shared_width=max(self.tab_widths[:2])
            self.tab_widths[:2]=[shared_width,shared_width]

        self.tab_width=self.tab_widths[-1]

        self.configure(height=px(self,44),width=sum(self.tab_widths)+px(self,8)*(len(self.labels)-1))

    def _scale_tabs(self):
        self._measure_tabs();self.draw()

    def _motion(self,event):

        hover=self._hit(event.x)

        if hover!=self.hover:

            self.hover=hover; self.draw()

    def _leave(self,_event):

        if self.hover!=-1:

            self.hover=-1; self.draw()

    def _hit(self,x):

        for index in range(len(self.labels)):

            left=self._left(index)

            if left<=x<=left+self.tab_widths[index]: return index

        return -1

    def _click(self,event):

        index=self._hit(event.x)

        if index>=0:
            self.focus_set()
            self.on_select(index)

    def _select_from_keyboard(self,index):
        self.on_select(index)
        return 'break'

    def select(self,index): self.selected=index; self.draw()

    def _left(self,index):

        left=sum(self.tab_widths[:index])+index*px(self,8)
        return max(left,self.winfo_width()-self.tab_width) if index==len(self.labels)-1 else left

    def draw(self):

        self.delete('all'); x=0
        focused=self.focus_get()==self

        for index,label in enumerate(self.labels):

            x=self._left(index)

            width=self.tab_widths[index]; y=px(self,1); bottom=px(self,42)

            selected=index==self.selected

            preset_style='Selected.Filter.TButton' if selected else 'Filter.TButton'

            state=('active',) if index==self.hover else ()

            fill=self.style.lookup(preset_style,'background',state=state)

            outline=self.style.lookup(preset_style,'bordercolor',state=state)

            foreground=self.style.lookup(preset_style,'foreground',state=state)

            left=x+1;right=x+width-1;tag=f'tab-{index}'

            self.create_rectangle(left,y,right,bottom,fill=fill,outline=outline,
                                  width=px(self,2) if selected and focused else 1,tags=tag)

            icon=self.icons[index];icon_width=self.icon_widths[index]

            tracking=self.label_tracking[index]

            tracked=abs(tracking)>.001

            label_width=(sum(self.font.measure(ch) for ch in label)+tracking*(len(label)-1)

                         if tracked else self.font.measure(label))

            start=x+(width-icon_width-px(self,8)-label_width)/2

            center_y=(y+bottom)/2

            if icon in ('waveform','gear','sliders'):

                icon_size=px(self,18)*.9 if icon in ('gear','sliders') else px(self,18)

                draw_ui_symbol(self,icon,start+(icon_width-icon_size)/2,center_y-icon_size/2+px(self,2),icon_size,ACCENT,tags=(tag,f'icon-{index}'))

            else:

                self.create_text(start,center_y+px(self,2),text=icon,font=self.font,fill=ACCENT,anchor='w',tags=(tag,f'icon-{index}'))

            if tracked:

                text_x=start+icon_width+px(self,8)

                for character in label:

                    self.create_text(text_x,center_y,text=character,font=self.font,

                                     anchor='w',fill=foreground,tags=(tag,))

                    text_x+=self.font.measure(character)+tracking

            else:

                self.create_text(start+icon_width+px(self,8),center_y,text=label,font=self.font,

                                 anchor='w',fill=foreground,tags=(tag,))

            x+=width+8



class HapticSlider(tk.Canvas):

    """Compact gold range control matching the app's visual theme."""

    def __init__(self,parent,variable,command,maximum=100,reference=None,background=CARD,width=200,*,minimum=0,step=None,ticks=()):

        self.ticks = ticks
        self._logical_height = 42 if ticks else 36 if reference is not None else 24
        super().__init__(parent,width=px(parent,width),height=px(parent,self._logical_height),bg=background,highlightthickness=0,borderwidth=0,takefocus=1,cursor='hand2')

        self.variable=variable; self.command=command; self.enabled=True

        self.label_font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=7)

        self.pad=max(px(self,9),(self.label_font.measure(f'{maximum}%')+1)//2+px(self,2)) if reference is not None else px(self,9)

        self.minimum=minimum; self.maximum=maximum; self.reference=reference;self._logical_width=width
        self.step = step
        watch_scale(self,self._scale_slider)

        self.bind('<Configure>',lambda _event:self.draw()); self.bind('<Button-1>',self._click); self.bind('<B1-Motion>',self._drag)

        self.bind('<KeyPress>',self._key); variable.trace_add('write',lambda *_:self.draw()); self.draw()

    def _scale_slider(self):
        self.pad=max(px(self,9),(self.label_font.measure(f'{self.maximum}%')+1)//2+px(self,2)) if self.reference is not None else px(self,9)
        self.configure(width=px(self,self._logical_width),height=px(self,self._logical_height));self.draw()

    def _set_from_x(self,x):

        width=max(self.winfo_width()-2*self.pad,1)

        value=self.minimum+(x-self.pad)*(self.maximum-self.minimum)/width
        self._set_value(value)

    def _set_value(self,value):
        value=max(self.minimum,min(self.maximum,value))
        if self.step is not None:
            index=int((value-self.minimum)/self.step+.5)
            value=self.minimum+index*self.step
        value = round(value, 1)
        if value == self.variable.get():
            return
        self.variable.set(value)
        self.command()

    def _click(self,event):

        if self.enabled: self.focus_set(); self._set_from_x(event.x)

    def _drag(self,event):

        if self.enabled: self._set_from_x(event.x)

    def _key(self,event):

        if not self.enabled: return 'break'

        value=self.variable.get()

        if event.keysym=='Home': value=self.minimum

        elif event.keysym=='End': value=self.maximum

        elif event.keysym in ('Left','Down','Prior'): value-=self.step or (10 if event.keysym=='Prior' else 1)

        elif event.keysym in ('Right','Up','Next'): value+=self.step or (10 if event.keysym=='Next' else 1)

        else: return

        self._set_value(value); return 'break'

    def set_enabled(self,enabled):

        if self.enabled==enabled:return
        self.enabled=enabled; self.configure(takefocus=int(enabled),cursor='hand2' if enabled else 'arrow'); self.draw()

    def draw(self):

        self.delete('all'); width=max(self.winfo_width(),2*self.pad+1); y=px(self,12); left=self.pad; right=width-self.pad

        span=self.maximum-self.minimum
        value=max(self.minimum,min(self.maximum,self.variable.get()))
        knob=left+(right-left)*(value-self.minimum)/span

        self.create_rectangle(left,y-px(self,3),right,y+px(self,3),fill='#242321',outline=BORDER,width=1)

        edge=ACCENT if self.enabled else DISABLED

        if knob>left: self.create_rectangle(left,y-px(self,2),knob,y+px(self,2),fill=edge,outline=edge,width=0)

        self.create_oval(knob-px(self,7),y-px(self,7),knob+px(self,7),y+px(self,7),fill=CARD,outline=edge,width=px(self,2))

        self.create_oval(knob-px(self,2),y-px(self,2),knob+px(self,2),y+px(self,2),fill=edge,outline=edge)

        if self.ticks:
            previous_end = 0
            remaining_width = sum(self.label_font.measure(label) + px(self,4) for _,label in self.ticks)
            for point, label in self.ticks:
                x=left+(right-left)*(point-self.minimum)/span
                color=ACCENT if self.enabled and point==self.reference else MUTED
                radius=px(self,1)
                dot_y=px(self,21)
                self.create_oval(x-radius,dot_y-radius,x+radius,dot_y+radius,fill=color,outline='')
                label_width=self.label_font.measure(label)
                label_left=max(previous_end,min(x-label_width/2,width-remaining_width))
                self.create_text(label_left,px(self,24),text=label,anchor='nw',fill=color,font=self.label_font)
                previous_end=label_left+label_width+px(self,4)
                remaining_width-=label_width+px(self,4)
        elif self.step is not None:
            for index,point in enumerate(range(self.minimum,self.maximum+1,self.step),start=1):
                x=left+(right-left)*(point-self.minimum)/span
                self.create_line(x,px(self,19),x,px(self,23),fill=ACCENT if point==self.reference else MUTED)
                self.create_text(x,px(self,23),text=f'{index}x',anchor='n',fill=MUTED,font=self.label_font)
        elif self.reference is not None:

            ref=left+(right-left)*(self.reference-self.minimum)/span

            self.create_line(ref,px(self,19),ref,px(self,23),fill=ACCENT)

            for x,label,anchor in ((left,f'{self.minimum}%','nw'),(ref,f'{self.reference}%','n'),(right,f'{self.maximum}%','ne')):

                self.create_text(x,px(self,23),text=label,anchor=anchor,fill=MUTED,font=self.label_font)



class App:

    def __init__(self,root):

        install_dpi(root)
        self.root=root; self.engine=None; self.connection=None; self.last_render=None; self.device_channel_cache={}

        self.active_process_pid=None; self.active_process_started=None; self.active_process_name=None

        self.process_check_interval=5.0; self.next_process_check=0.0

        self._stopping=False; self._stop_callbacks=[]; self._stop_results=queue.SimpleQueue()

        self._stop_message=None; self._closing=False; self._close_requested=False; self._saved_preferences=None; self._next_stop_retry=0.

        self.selected_tab=0; self._diagnostics_text=None
        self._refresh_results=queue.SimpleQueue()

        self._diagnostic_spacing_job=None;self._diagnostic_spacing=None

        self._preset_selection=None; self._applying_preset=False

        self.mute_shortcut=MuteShortcut(); self._shortcut_dialog=None

        root.title(f'DS5Light v{APP_VERSION} - Studio'); root.configure(bg=BG,borderwidth=0,highlightthickness=0)

        root.iconbitmap(default=str(Path(__file__).resolve().parent/'assets'/'dslight.ico'))

        fit_window(root,860,1000,logical=True,min_width=px(root,860),min_height=px(root,860))

        root.bind('<Map>',lambda event:root.after_idle(lambda:apply_windows_titlebar_theme(root)) if event.widget is root else None,add='+')

        root.after(150,lambda:apply_windows_titlebar_theme(root))

        style=ttk.Style(root); style.theme_use('clam')

        style.configure('.',font=(_ui_tr('맑은 고딕'),10),background=CARD,foreground=FG)

        style.configure('TFrame',background=CARD)

        style.configure('TLabel',background=CARD,foreground=FG)

        style.configure('Muted.TLabel',foreground=MUTED)

        style.configure('TButton',padding=(12,6),background='#242321',foreground=FG,bordercolor=BORDER,relief='flat')

        style.map('TButton',background=[('disabled','#202020'),('active','#303030')],foreground=[('disabled',DISABLED)])

        style.configure('Accent.TButton',background=ACCENT,foreground='#211a0d',font=(_ui_tr('맑은 고딕'),10,'bold'))

        style.map('Accent.TButton',background=[('disabled','#242424'),('active','#e7c875')],foreground=[('disabled',DISABLED)])

        style.configure('Selected.TButton',background='#332b19',foreground='#f1d58c',bordercolor=ACCENT)

        # Omit Button.focus so these choices never draw a dotted inner rectangle.

        style.layout('Filter.TButton',[('Button.border',{'sticky':'nswe','children':[

            ('Button.padding',{'sticky':'nswe','children':[('Button.label',{'sticky':'nswe'})]})]})])

        style.layout('Footer.TButton',style.layout('Filter.TButton'))
        for option in ('bordercolor','lightcolor','darkcolor'):
            style.map('Footer.TButton',**{option:[('focus','!disabled',ACCENT),('!focus',BORDER)]})

        style.configure('Accent.Footer.TButton',background=ACCENT,foreground='#211a0d',font=(_ui_tr('맑은 고딕'),10,'bold'))

        style.map('Accent.Footer.TButton',background=[('disabled','#242424'),('active','#e7c875')],foreground=[('disabled',DISABLED)])

        style.configure('Filter.TButton',padding=(12,6),borderwidth=1,relief='solid',

                        bordercolor=BORDER,lightcolor=BORDER,darkcolor=BORDER)

        style.map('Filter.TButton',bordercolor=[('!disabled',BORDER)],

                  lightcolor=[('!disabled',BORDER)],darkcolor=[('!disabled',BORDER)])

        style.configure('Selected.Filter.TButton',background='#332b19',foreground='#f1d58c',

                        bordercolor=ACCENT,lightcolor=ACCENT,darkcolor=ACCENT)

        style.map('Selected.Filter.TButton',background=[('active','#42351d'),('!disabled','#332b19')],

                  bordercolor=[('disabled',BORDER),('!disabled',ACCENT)],

                  lightcolor=[('disabled',BORDER),('!disabled',ACCENT)],darkcolor=[('disabled',BORDER),('!disabled',ACCENT)])

        self.filter_corner=tk.PhotoImage(master=root,width=11,height=11)

        for y in range(11):self.filter_corner.put(ACCENT,to=(0,y,11-y,y+1))

        style.element_create('Filter.corner','image',self.filter_corner)

        style.layout('Selected.Filter.TButton',[('Button.border',{'sticky':'nswe','children':[

            ('Filter.corner',{'sticky':'nw'}),

            ('Button.padding',{'sticky':'nswe','children':[('Button.label',{'sticky':'nswe'})]})]})])

        style.configure('TCombobox',fieldbackground='#111110',background='#242321',arrowcolor=MUTED,bordercolor=BORDER,lightcolor=BORDER,darkcolor=BORDER,focuscolor=ACCENT,padding=7)


        style.map('TCombobox',fieldbackground=[('disabled','#201f1c'),('readonly','#111110')],foreground=[('disabled',DISABLED),('readonly',FG)],bordercolor=[('focus',ACCENT),('!focus',BORDER)])

        install_combobox_selection_cleanup(root,FG,'#111110',DISABLED,'#201f1c')

        style.configure('TEntry',fieldbackground='#111110',bordercolor=BORDER,padding=6)

        entry_border='#3b3b3b';entry_disabled_border='#2c2c2c'

        style.configure('Studio.TEntry',fieldbackground='#111110',foreground=FG,

                        bordercolor=entry_border,lightcolor=entry_border,darkcolor=entry_border,

                        focuscolor=entry_border,borderwidth=1,padding=6)

        for option in ('bordercolor','lightcolor','darkcolor','focuscolor'):

            style.map('Studio.TEntry',**{option:[('disabled',entry_disabled_border),('!disabled',entry_border)]})

        style.configure('TCheckbutton',background=CARD,foreground=FG,indicatorcolor='#111110')

        style.map('TCheckbutton',foreground=[('disabled',DISABLED)],background=[('active',CARD)],

                  indicatorcolor=[('disabled','#242321'),('selected',ACCENT),('active','#332b19'),('!selected','#111110')])

        style.configure('TRadiobutton',background=CARD,foreground=FG,indicatorcolor='#111110')

        style.map('TRadiobutton',foreground=[('disabled',DISABLED)],background=[('active',CARD)],

                  indicatorcolor=[('disabled','#242321'),('selected',ACCENT),('active','#332b19'),('!selected','#111110')])

        style.configure('Process.Treeview',background='#111110',fieldbackground='#111110',foreground=FG,rowheight=28,borderwidth=0,relief='flat',bordercolor=BORDER,lightcolor=BORDER,darkcolor=BORDER,focuscolor=ACCENT)

        style.map('Process.Treeview',background=[('selected','#4a3b1c')],foreground=[('selected','#f6e6b9')],

                  bordercolor=[('focus',BORDER),('!focus',BORDER)],lightcolor=[('focus',BORDER),('!focus',BORDER)],darkcolor=[('focus',BORDER),('!focus',BORDER)])

        self.process_inset=tk.PhotoImage(master=root,width=8,height=1)

        style.element_create('Process.leading','image',self.process_inset)

        style.layout('Process.Treeview.Item',[('Treeitem.padding',{'sticky':'nswe','children':[

            ('Process.leading',{'side':'left','sticky':''}),

            ('Treeitem.image',{'side':'left','sticky':''}),('Treeitem.text',{'side':'left','sticky':''})]})])

        style.configure('Treeview.Heading',background='#242321',foreground=MUTED,font=(_ui_tr('맑은 고딕'),9,'bold'),relief='flat',bordercolor=BORDER)

        style.map('Treeview.Heading',background=[('active','#303030')],foreground=[('active',FG)])

        style.configure('Horizontal.TScale',background=CARD,troughcolor=BORDER)

        style.configure('TScrollbar',background='#242424',troughcolor='#111110',arrowcolor=MUTED,bordercolor=BORDER,lightcolor=BORDER,darkcolor=BORDER,gripcount=0,relief='flat')

        style.map('TScrollbar',background=[('disabled','#202020'),('pressed','#484848'),('active','#363636')],arrowcolor=[('disabled',DISABLED),('active',FG)])
        scale_styles(root,style,('.', 'Accent.Footer.TButton', 'Accent.TButton', 'Filter.TButton', 'Horizontal.TScale', 'Muted.TLabel', 'Process.Treeview', 'Selected.Filter.TButton', 'Selected.TButton', 'Studio.TEntry', 'TButton', 'TCheckbutton', 'TCombobox', 'TEntry', 'TFrame', 'TLabel', 'TRadiobutton', 'TScrollbar', 'Treeview.Heading'))

        root.option_add('*TCombobox*Listbox.background','#111110'); root.option_add('*TCombobox*Listbox.foreground',FG)

        root.option_add('*TCombobox*Listbox.selectBackground','#4a3b1c')

        config_path=Path(sys.executable).parent/'default_config.json' if getattr(sys,'frozen',False) else Path(__file__).with_name('default_config.json')

        self.config_error=None

        try:

            self.controls=Controls(**json.loads(config_path.read_text(encoding='utf-8'))) if config_path.exists() else Controls()

            if (self.controls.mode not in ('normal','pure') or not 0<=self.controls.strength<=1 or self.controls.limiter not in ('soft','hard')

                or type(self.controls.gain) not in (int,float) or not 0<=self.controls.gain<=HAPTIC_GAIN_MAX):

                raise ValueError(_ui_tr('PC 기본 설정 오류'))

        except Exception as exc:

            self.controls=Controls(); self.config_error=str(exc)

        app_directory=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent

        preference_path=app_directory/'preferences.json'

        if '--preferences-test-path' in sys.argv:

            preference_path=Path(sys.argv[sys.argv.index('--preferences-test-path')+1])
        elif getattr(sys,'frozen',False):
            from portable_settings import choose_path
            user_root=Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'DS5Light'
            preference_path=choose_path(preference_path,user_root,lambda:messagebox.askyesno(
                ui_text('설정 저장 위치','Settings location'),
                ui_text('앱 폴더에 설정을 저장할 수 없습니다. 이 설치본의 설정을 LocalAppData에 저장할까요?',
                        'The app folder is read-only. Save settings for this copy in LocalAppData?'),parent=root))

        self.preference_store=PreferenceStore(preference_path)

        # Portable settings are authoritative. Missing local settings use the

        # current defaults instead of silently importing an older AppData copy.

        prefs=self.preference_store.load()
        self.follow_studio_filter_defaults=(not prefs['remember_last']
                                            or prefs['follow_studio_filter_defaults'])

        if prefs['remember_last']:

            try: self.controls=Controls(**prefs['controls'])

            except (TypeError,ValueError): pass

        gain_notice=self._legacy_gain_notice(self.controls.gain)
        self.controls=replace(self.controls,mode='normal',gain=self._slider_gain(self.controls.gain))

        saved_width=max(860,min(10000,int(prefs.get('window_width',px(root,860)))))

        saved_height=max(860,min(10000,int(prefs.get('window_height',px(root,1000)))))

        fit_window(root,saved_width,saved_height,min_width=px(root,860),min_height=px(root,860))

        self._preferences_ready=False; self._preferences_job=None
        self._preferences_busy=False;self._preferences_pending=False
        self._preferences_results=queue.SimpleQueue();self._preferences_flush=None
        self.file_save_busy=False
        self._after_file_save=None

        self._process_refresh_running=False; self._process_snapshot=[]; self._process_sampler=ProcessSampler()

        self._auto_start_attempted=False

        preset_path=Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'DS5Light'/'presets.json'

        if '--preset-test-path' in sys.argv: preset_path=Path(sys.argv[sys.argv.index('--preset-test-path')+1])

        self.store=PresetStore(preset_path); self.desired_game=prefs['game_exe'] if prefs['remember_last'] else ''; self.game_map={}; self.game_names={}

        self.device_error=None

        try: self.ds=devices()

        except Exception as exc: self.ds=[]; self.device_error=str(exc)

        self.inputs=[AUTO]+[d['name'] for d in self.ds if d.get('isLoopbackDevice') and not any(name in d['name'].lower() for name in ('dualsense','studio xinput experiment'))]

        self.outputs=[AUTO]+[d['name'] for d in self.ds if d['maxOutputChannels']>=4 and not d.get('isLoopbackDevice')]

        c=self.controls

        restore=prefs if prefs['remember_last'] else {}

        scope=restore.get('scope','device')

        channel_value=0 if restore.get('channel_auto',True) else restore.get('channels',0)

        self.scope=tk.StringVar(value=scope); self.channel=tk.StringVar(value=next((k for k,v in CHANNELS.items() if v==channel_value),list(CHANNELS)[0]))

        source=display_device(restore.get('input','')) if restore.get('input') else AUTO

        destination=display_device(restore.get('output','')) if restore.get('output') else AUTO

        self.source=tk.StringVar(value=source if source in self.inputs else AUTO); self.destination=tk.StringVar(value=destination if destination in self.outputs else AUTO)

        self.mode=tk.StringVar(value=c.mode); self.filter_on=tk.BooleanVar(value=not c.bypass)

        self.strength=tk.DoubleVar(value=c.strength*100); self.bg=tk.BooleanVar(value=c.background); self.transient=tk.BooleanVar(value=c.transient)

        self.gain=tk.DoubleVar(value=c.gain*100); self.impact=tk.DoubleVar(value=c.impact*100)

        self.auto_apply_game=tk.BooleanVar(value=False); self.binding_text=tk.StringVar(value='')

        self.center=tk.BooleanVar(value=c.center); self.rear=tk.BooleanVar(value=c.rear); self.lfe=tk.BooleanVar(value=c.lfe)

        self.limiter=tk.StringVar(value=next(k for k,v in LIMITERS.items() if v==c.limiter))

        self.remember_last=tk.BooleanVar(value=prefs['remember_last']); self.auto_start=tk.BooleanVar(value=prefs['auto_start'])

        self.mute_binding=validate_binding(prefs['mute_shortcut'])

        self.mute_enabled=tk.BooleanVar(value=self.mute_binding['enabled'])

        self.mute_key_label=tk.StringVar(value=binding_label(self.mute_binding))

        self.process_sort=tk.StringVar(value=restore.get('process_sort','audio'))

        self.process_sort_label=tk.StringVar(value=next((k for k,v in PROCESS_SORTS.items() if v==self.process_sort.get()),_ui_tr('오디오 출력')))

        self.slot_name=tk.StringVar(value=_ui_tr('게임 설정')); self.notice=tk.StringVar(value=gain_notice)

        self.status=tk.StringVar(value=_ui_tr('정지'))

        # Organized two-tab layout: process capture, haptics, then device and launch settings.

        outer=tk.Frame(root,bg=BG); outer.pack(fill='both',expand=True,padx=PAGE_MARGIN_X,pady=(PAGE_MARGIN_Y,PAGE_MARGIN_X)); outer.columnconfigure(0,weight=1); outer.rowconfigure(1,weight=1)

        self.header=head=tk.Frame(outer,bg=BG)

        head.grid(row=0,column=0,sticky='ew',pady=(0,SPACE_LG))

        head.columnconfigure(0,weight=1);head.rowconfigure(0,weight=1)

        brand=tk.Frame(head,bg=BG);brand.grid(row=0,column=0,sticky='w',padx=(15,0))

        root.tk.call('lappend','auto_path',str(Path(__file__).resolve().parent/'vendor'/'tksvg0.16'))

        root.tk.call('package','require','tksvg','0.16')

        self.battery=BatteryMonitor()

        self.controller_presence=ControllerPresence()

        self.idle_presence=IdleControllerPresence()

        self._reconnect_wait_engine=None;self._reconnect_wait_since=None

        self.run_intent=RunIntent();self.profile_watch=ProfileWatch();self.profile_watch_enabled='--smoke-test' not in sys.argv

        self.brand_wordmark=BatteryLogo(brand,Path(__file__).resolve().parent/'assets'/'ds5-light-logo.svg',BG)

        self.brand_wordmark.pack(side='left')

        tab_area=tk.Frame(outer,bg=BG); tab_area.grid(row=1,column=0,sticky='nsew'); tab_area.columnconfigure(0,weight=1); tab_area.rowconfigure(1,weight=1)

        self.page_outline=PageOutline(tab_area); self.page_outline.grid(row=1,column=0,sticky='nsew')

        self.pages=self.page_outline.content

        self.game_page=tk.Frame(self.pages,bg=BG); self.device_page=tk.Frame(self.pages,bg=BG)

        self.game_page.grid(row=0,column=0,sticky='nsew')
        self.device_page.grid(row=0,column=0,sticky='nsew')

        self.game_page.configure(height=620); self.game_page.grid_propagate(False)

        self.device_page.configure(height=620); self.device_page.grid_propagate(False)

        self.studio_page=tk.Frame(self.pages,bg=BG);self.studio_page.grid(row=0,column=0,sticky='nsew')

        self.studio_settings=StudioSettings(self,self.studio_page)

        self.tabs=TabStrip(tab_area,[_ui_tr('오디오햅틱'),ui_text('설정·진단','Settings.Diag'),_ui_tr('Studio 설정')],self.select_tab)
        tab_offset=px(tab_area,10)
        self.tabs.grid(row=0,column=0,sticky='ew',pady=(tab_offset,max(0,16-tab_offset)))

        self.pages.rowconfigure(0,weight=1); self.pages.columnconfigure(0,weight=1)

        self.select_tab(0)

        self.game_page.columnconfigure(0,weight=1); self.game_page.rowconfigure(0,weight=1)



        capture_box=self.card(self.game_page); capture_box.grid(row=0,column=0,sticky='nsew',pady=(0,SPACE_LG))

        capture=capture_box.content; capture.columnconfigure(0,weight=1); capture.rowconfigure(2,weight=1)

        caphead=ttk.Frame(capture); caphead.grid(row=0,column=0,sticky='ew')

        self.section_title(caphead,_ui_tr('캡처 모드')).pack(side='left')

        self.scope_buttons=[]

        for text,value in [(_ui_tr('장치 전체'),'device'),(_ui_tr('선택한 게임만'),'process')]:

            b=RadioChoice(caphead,text=text,value=value,variable=self.scope,command=self.scope_changed,

                          background=CARD,foreground=FG,muted=MUTED,accent=ACCENT,disabled=DISABLED)

            b.pack(side='right',padx=(SPACE_LG,0)); self.scope_buttons.append(b)

        proc_head=ttk.Frame(capture); proc_head.grid(row=1,column=0,sticky='ew',pady=(SPACE,4))

        ttk.Label(proc_head,text=_ui_tr('실행 중인 프로세스'),style='Muted.TLabel').pack(side='left')

        self.refresh_button=ttk.Button(proc_head,text=_ui_tr('↻ 새로 고침'),command=self.refresh_games,style='Footer.TButton'); self.refresh_button.pack(side='right')

        self.process_sort_box=ttk.Combobox(proc_head,textvariable=self.process_sort_label,values=list(PROCESS_SORTS),state='readonly',width=13,

                                        postcommand=self.scroll_processes_to_top)

        self.process_sort_box.pack(side='right',padx=(0,8)); self.process_sort_box.bind('<<ComboboxSelected>>',self.process_sort_changed)

        tablewrap=tk.Frame(capture,bg='#111110',highlightbackground=BORDER,highlightcolor=BORDER,highlightthickness=1,takefocus=0)

        tablewrap.grid(row=2,column=0,sticky='nsew')

        self.process_table=ttk.Treeview(tablewrap,columns=('audio','cpu','started'),show='tree headings',height=5,selectmode='browse',style='Process.Treeview')

        self.process_table.tag_configure('process',font=(_ui_tr('맑은 고딕'),10,'bold'))

        self.process_dots=[circle_image(root,color) for color in ('#e1b65d','#6cbfb0','#a49be2','#e59177','#9fc47b','#da8fc1','#82b5df','#d7c078')]

        self.process_dot_colors={}; self._dot_random=random.Random()

        self.process_table.heading('#0',text=_ui_tr('프로세스')); self.process_table.heading('cpu',text=_ui_tr('CPU 사용률')); self.process_table.heading('started',text=_ui_tr('실행 시작'))

        self.process_table.heading('audio',text=_ui_tr('오디오 출력'))

        self.process_table.heading('cpu',text='CPU')
        for column, sort in (('#0','name'),('audio','audio'),('cpu','cpu'),('started','recent')):
            self.process_table.heading(column,command=lambda key=sort:self.sort_processes(key))

        self.process_table.column('#0',width=420,anchor='w',stretch=True,minwidth=180)

        metric_font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=10,weight='bold')

        metric_width=max(100,*(metric_font.measure(label)+24 for label in (_ui_tr('오디오 출력'),'CPU',_ui_tr('실행 시작'))))

        for column in ('audio','cpu','started'):

            self.process_table.column(column,width=metric_width,minwidth=metric_width,anchor='center',stretch=False)

            self.process_table.heading(column,anchor='center')

        scroll=ttk.Scrollbar(tablewrap,orient='vertical',command=self.process_table.yview); self.process_table.configure(yscrollcommand=scroll.set)

        self.process_table.pack(side='left',fill='both',expand=True); scroll.pack(side='right',fill='y')

        self.process_table.bind('<<TreeviewSelect>>',self.process_selected)

        self.global_capture_overlay=GlobalCaptureOverlay(tablewrap,text=_ui_tr('전역 캡처'))
        FieldTip(self.global_capture_overlay.label,lambda:_ui_tr('오디오햅틱을 사용하려면 Studio 프로필의 오디오햅틱 모드를 Mix 또는 Replace로 변경하세요.') if self.studio.haptics_blocked else '')

        self.game=ttk.Combobox(capture,state='disabled'); self.game.bind('<<ComboboxSelected>>',self.game_selected)

        self.notice_label=ttk.Label(capture,textvariable=self.notice,style='Muted.TLabel',font=(_ui_tr('맑은 고딕'),9)); self.notice_label.grid(row=3,column=0,sticky='ew',pady=(4,0))

        self.notice.trace_add('write',lambda *_:self._update_notice_layout()); self._update_notice_layout()

        presetbar=ttk.Frame(capture); presetbar.grid(row=5,column=0,sticky='ew',pady=(SPACE,0))

        ttk.Label(presetbar,text=_ui_tr('게임 프리셋'),style='Muted.TLabel').pack(side='left',padx=(0,SPACE))

        self.slot=ttk.Combobox(presetbar,state='readonly',width=14); self.slot.pack(side='left',fill='x',expand=True); self.slot.bind('<<ComboboxSelected>>',self.slot_selected)

        self.load_button=ttk.Button(presetbar,text=_ui_tr('불러오기'),command=self.load_slot,style='Footer.TButton'); self.load_button.pack(side='left',padx=SPACE)

        self.game_save_button=ttk.Button(presetbar,text=_ui_tr('저장'),command=self.save_prompt,style='Footer.TButton');self.game_save_button.pack(side='left')

        HoverHint(self.game_save_button,_ui_tr('현재 DS5Light 설정을 이 PC의 게임 프리셋에 저장합니다.'))

        bindingbar=presetbar

        self.binding_check=CircleCheck(bindingbar,text=_ui_tr('이 게임에 자동 적용'),variable=self.auto_apply_game,command=self._update_binding_display,

                                      background=CARD,foreground=FG,muted=BORDER,accent=ACCENT,disabled=DISABLED)

        self.binding_check.pack(side='left',padx=(SPACE,0))



        self.studio_card=self.card(self.game_page);self.studio_card.grid(row=1,column=0,sticky='ew',pady=(0,SPACE_LG))

        self.studio=StudioPanel(self,self.studio_card.content)

        cards=tk.Frame(self.game_page,bg=BG); cards.grid(row=2,column=0,sticky='ew')
        cards.columnconfigure(0,weight=1,uniform='cards'); cards.columnconfigure(1,weight=1,uniform='cards')

        left_cards=tk.Frame(cards,bg=BG)
        left_cards.grid(row=0,column=0,sticky='nsew',padx=(0,SPACE_LG//2))
        left_box=self.card(left_cards); left_box.pack(fill='x'); left=left_box.content
        gain_card=self.card(left_cards); gain_card.pack(fill='both',expand=True,pady=(SPACE,0))
        self.gain_frame=gain_card.content
        gain_heading=ttk.Frame(self.gain_frame); gain_heading.pack(fill='x')
        gain_title=self.section_title(gain_heading,_ui_tr('오디오햅틱 세기'))
        gain_title.pack(side='left')
        volume_hint=_ui_tr(AUDIO_HAPTIC_VOLUME_HINT)
        HoverHint(gain_title,volume_hint)
        gain_help=ui_text(
            '기본값은 1x입니다. 공유 출력에서는 패드 스피커 자동 음소거가 확인될 때만 앱 세기를 적용합니다. '
            '그 외에는 Studio 설정에서 세기를 조절하세요. 독점 출력에서는 Rear 햅틱에만 적용합니다.',
            _ui_tr('기본 1x. 공유 출력에서는 Studio의 패드 스피커 자동 음소거가 확인될 때 앱 세기를 적용합니다. 음소거가 꺼져 있거나 확인되지 않으면 앱은 1x로 출력합니다. 이때는 Studio 설정에서 오디오햅틱 세기를 조절하세요. 독점 Rear에서는 앱 세기가 Rear 햅틱 신호에만 적용됩니다.'))
        self.filter_help_icon(gain_heading,volume_hint+'\n\n'+gain_help).pack(side='left',padx=(5,0))
        self.gain_value=ttk.Label(gain_heading,text='1x',foreground=ACCENT)
        self.gain_value.pack(side='right')
        self.gain_limit=ttk.Label(gain_heading,text='',style='Muted.TLabel')
        self.gain_limit.pack(side='right',padx=(0,4))
        HoverHint(self.gain_value,lambda:volume_hint+'\n'+gain_help)
        self.gain_slider=HapticSlider(self.gain_frame,self.gain,lambda: self.edit_filter_controls(slider=True),
                                     minimum=100,maximum=round(HAPTIC_GAIN_MAX*100),step=100,
                                     reference=100,background=CARD,width=200)
        self.gain_slider.pack(fill='x',expand=True,pady=(SPACE,0))
        HoverHint(self.gain_slider,volume_hint)

        right_box=self.card(cards); right_box.grid(row=0,column=1,sticky='nsew',padx=(SPACE_LG//2,0)); right=right_box.content

        channel_row=ttk.Frame(left);channel_row.pack(fill='x')
        self.section_title(channel_row,_ui_tr('채널 구성')).pack(side='left')
        self.filter_help_icon(channel_row,_ui_tr(
            '5.1·7.1은 센터·서라운드·LFE를 합산하고 초과분을 자릅니다. 채널 배치를 확인할 수 없으면 앞 두 채널만 사용합니다.')).pack(side='left',padx=(4,SPACE))
        self.channel_choice=ttk.Combobox(channel_row,values=list(CHANNELS),
                                        textvariable=self.channel,state='readonly',width=15)
        self.channel_choice.pack(side='right',fill='x',expand=True)
        self.channel_choice.bind('<<ComboboxSelected>>',lambda e:self.update_controls())

        fh=ttk.Frame(right); fh.pack(fill='x')

        self.section_title(fh,_ui_tr('오디오햅틱 필터')).pack(side='left')

        self.filter_switch=Switch(fh,self.filter_on,self.edit_filter_controls); self.filter_switch.pack(side='right')

        self.filter_badge=ttk.Label(fh); self.filter_badge.pack(side='right',padx=7)

        self.filter_widgets=[]

        filter_rows=ttk.Frame(right);filter_rows.pack(fill='both',expand=True,pady=(px(right,16),0))
        filter_rows.columnconfigure(0,weight=1)
        for index,(label,var,key) in enumerate([(_ui_tr('배경 억제량'),self.strength,'strength'),(_ui_tr('충격 보존'),self.impact,'impact')]):

            filter_rows.rowconfigure(index,weight=1,uniform='filter_rows')
            group=ttk.Frame(filter_rows);group.grid(row=index,column=0,sticky='nsew',pady=(SPACE,0))
            row=ttk.Frame(group);row.pack(fill='x')

            ttk.Label(row,text=label,style='Muted.TLabel').pack(side='left')

            description=(ui_text('높일수록 배경음의 진동을 줄입니다. 너무 높이면 약한 효과음도 줄어듭니다.',
                                 _ui_tr('높일수록 배경음의 지속적인 진동을 줄입니다. 너무 높이면 약한 효과음도 줄어들 수 있습니다.')) if key=='strength'

                         else ui_text('높일수록 필터가 타격의 첫 진동을 더 많이 살립니다.',
                                      _ui_tr('높일수록 배경 진동을 줄이는 동안 타격의 순간적인 진동을 더 살립니다.')))

            self.filter_help_icon(row,description).pack(side='left',padx=(5,0))

            value=ttk.Label(row);value.pack(side='right')

            setting = 0 if key=='strength' else 1
            mix_value = round(100*MIX_FILTER_RECOMMENDED[setting])
            replace_value = round(100*REPLACE_FILTER_RECOMMENDED[setting])
            ticks=((mix_value,ui_text('믹스','Mix')),
                   (replace_value,ui_text('대체','Replace')))
            slider=HapticSlider(group,var,lambda: self.edit_filter_controls(slider=True),reference=mix_value,ticks=ticks);slider.pack(fill='x')

            if key=='strength':self.scale=slider;self.value_label=value

            else:self.impact_slider=slider;self.impact_label=value

            HoverHint(slider, lambda help_text=description: help_text if self.filter_on.get()
                      else ('오디오햅틱 필터를 켜면 조절할 수 있습니다.' if LANGUAGE == 'ko'
                            else 'Turn on the audio haptics filter to adjust this option.'))
            self.filter_widgets.append(slider)

        self.device_page.columnconfigure(0,weight=1);self.device_page.rowconfigure(3,weight=1)

        device_card=self.card(self.device_page)
        device_card.grid(row=0,column=0,sticky='ew',pady=(0,SPACE_LG))
        device_fields=device_card.content

        device_fields.columnconfigure(0,weight=1,uniform='device_fields');device_fields.columnconfigure(1,weight=1,uniform='device_fields')

        self.conn_widgets={};self.device_refresh_buttons=[]

        for column,(label,var,values,key) in enumerate([(_ui_tr('입력 장치'),self.source,self.inputs,'source'),(_ui_tr('출력 장치 · DualSense'),self.destination,self.outputs,'output')]):

            cell=ttk.Frame(device_fields);cell.grid(row=0,column=column,sticky='ew',padx=(0,SPACE_LG//2) if column==0 else (SPACE_LG//2,0))

            self.section_title(cell,label).pack(anchor='w',pady=(0,4))

            row=ttk.Frame(cell);row.pack(fill='x')

            box=ttk.Combobox(row,values=values,textvariable=var,state='readonly',width=16)

            box.pack(side='left',fill='x',expand=True);box.bind('<<ComboboxSelected>>',lambda e:self.update_controls());self.conn_widgets[key]=box

            HoverHint(box,_ui_tr('사용할 오디오 장치를 자동으로 선택합니다.') if LANGUAGE=='ko' else 'Automatically select the audio device to use.')

            button=ttk.Button(row,text=_ui_tr('새로 고침'),command=self.refresh_devices,style='Footer.TButton')

            button.pack(side='left',padx=(SPACE,0));self.device_refresh_buttons.append(button)

        self.conn_widgets['channel']=self.channel_choice

        self.run_card=self.card(self.device_page);self.run_card.grid(row=1,column=0,sticky='ew',pady=(0,SPACE_LG));run_card=self.run_card.content

        ttk.Label(run_card,text=_ui_tr('실행 옵션'),font=(_ui_tr('맑은 고딕'),12,'bold')).grid(row=0,column=0,sticky='w',padx=(0,SPACE_LG))

        self.launch_checks=[]

        for text,var,command in [(_ui_tr('마지막 설정 복원'),self.remember_last,self.schedule_preferences_save),(_ui_tr('실행 시 자동 시작'),self.auto_start,self.auto_start_changed)]:

            check=CircleCheck(run_card,text=text,variable=var,command=command,

                              background=CARD,foreground=FG,muted=BORDER,accent=ACCENT,disabled=DISABLED)

            check.grid(row=0,column=len(self.launch_checks)+1,sticky='w',padx=(0,SPACE_LG));self.launch_checks.append(check)

        run_card.columnconfigure(3,weight=1)
        ttk.Label(run_card,text=_ui_tr('언어')).grid(row=0,column=3,sticky='e',padx=(0,SPACE))

        self.language_choice=ttk.Combobox(run_card,values=['한국어','English'],state='readonly',width=8)

        self.language_choice.set('한국어' if LANGUAGE=='ko' else 'English')

        self.language_choice.grid(row=0,column=4,sticky='w')

        self.language_choice.bind('<<ComboboxSelected>>',self.change_language)

        self.mute_card=self.card(self.device_page);self.mute_card.grid(row=2,column=0,sticky='ew',pady=(0,SPACE_LG));mute_card=self.mute_card.content

        mute_card.columnconfigure(2,weight=1)

        ttk.Label(mute_card,text=_ui_tr('마이크 버튼 키보드매핑'),font=(_ui_tr('맑은 고딕'),12,'bold')).grid(row=0,column=0,sticky='w',padx=(0,SPACE_LG*2))

        self.mute_check=CircleCheck(mute_card,text=_ui_tr('사용'),variable=self.mute_enabled,command=self.mute_shortcut_changed,

                                   background=CARD,foreground=FG,muted=BORDER,accent=ACCENT,disabled=DISABLED)

        self.mute_check.grid(row=0,column=1,sticky='w',padx=(0,SPACE_LG))

        ttk.Label(mute_card,textvariable=self.mute_key_label,anchor='w',width=1).grid(row=0,column=2,sticky='ew',padx=(0,SPACE_LG))

        self.mute_configure=ttk.Button(mute_card,text=_ui_tr('키 지정'),command=self.configure_mute_shortcut,style='Footer.TButton')

        self.mute_configure.grid(row=0,column=3,sticky='e',padx=(0,SPACE_LG))

        self.mute_state=tk.StringVar(value=_ui_tr('꺼짐'))

        FieldTip(self.mute_configure,self.mute_state.get)

        diagnostics_box=self.card(self.device_page);diagnostics_box.grid(row=3,column=0,sticky='nsew');diagnostics_card=diagnostics_box.content

        diagnostic_header=ttk.Frame(diagnostics_card);diagnostic_header.pack(fill='x',pady=(0,SPACE))
        ttk.Label(diagnostic_header,text=_ui_tr('오디오 진단'),font=(_ui_tr('맑은 고딕'),12,'bold')).pack(side='left')
        self.device_diagnostics_button=ttk.Button(diagnostic_header,text=_ui_tr('장치 진단 시험'),command=lambda:open_diagnostics(self))
        self.device_diagnostics_button.pack(side='right')
        if BUILD_ID != 'source':
            self.app_build_label = ttk.Label(diagnostic_header, style='Muted.TLabel',
                                             text=ui_text('앱 빌드', 'App build') + ' ' + BUILD_ID)
            self.app_build_label.pack(side='left', padx=(SPACE, 0))
        FieldTip(self.device_diagnostics_button,lambda:getattr(self,'device_diagnostics_hint',_ui_tr('지원 펌웨어에서 사용할 수 있습니다.')))

        diagnostic_content=tk.Frame(diagnostics_card,bg=CARD);diagnostic_content.pack(fill='both',expand=True)

        diagnostic_content.columnconfigure(0,weight=1);diagnostic_content.rowconfigure(0,weight=1)

        self._diagnostic_font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=10)

        self._diagnostic_images=[tk.PhotoImage(master=root,file=str(Path(__file__).resolve().parent/'assets'/f'diagnostic-bg-{size}.png')) for size in (120,160,240,320)]

        self.diagnostics_body=DiagnosticCanvas(diagnostic_content,font=self._diagnostic_font,

                                              foreground=MUTED,background=CARD,images=self._diagnostic_images)

        self.diagnostics_body.set_text(_ui_tr('오디오 엔진이 정지 상태입니다.'))

        diagnostic_scroll=AutoScrollbar(diagnostic_content,orient='vertical',command=self.diagnostics_body.yview)

        diagnostic_scroll.grid(row=0,column=1,sticky='ns',padx=(SPACE,0));diagnostic_scroll.grid_remove()

        self.diagnostics_body.set_scrollcommand(diagnostic_scroll.set)

        self.diagnostics_body.grid(row=0,column=0,sticky='nsew')

        self.diagnostics_body.bind('<Configure>',self._schedule_diagnostic_spacing,add='+')

        self.connection=self.device_page



        self.footer=self.card(outer); self.footer.grid(row=2,column=0,sticky='ew',pady=(16,0))

        footer=self.footer.content

        footer.columnconfigure(0,weight=1)

        footer.rowconfigure(0,weight=1,uniform='footer'); footer.rowconfigure(1,weight=1,uniform='footer')

        self._status_font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=11,weight='bold')

        self._status_small_font=tkfont.Font(family=_ui_tr('맑은 고딕'),size=9)

        self._status_display=tk.StringVar(value=self.status.get())

        self.status_label=ttk.Label(footer,textvariable=self._status_display,style='Muted.TLabel',width=1,anchor='w',font=self._status_font)

        self.status_label.grid(row=0,column=0,sticky='ew',padx=(0,SPACE_LG))

        self.status_label.bind('<Configure>',self._fit_status_text)
        self.status_label.bind('<Button-1>',self._show_status_details)
        self.status_label.bind('<Return>',self._show_status_details)
        self.status_label.bind('<space>',self._show_status_details)

        HoverHint(self.status_label,lambda:self.status.get())

        self.status.trace_add('write',self._fit_status_text)

        footer_meta=ttk.Frame(footer); footer_meta.grid(row=1,column=0,sticky='ew')

        self.connection_summary=tk.Label(footer_meta,bg=CARD,fg=MUTED,width=1,anchor='w',font=(_ui_tr('맑은 고딕'),10)); self.connection_summary.pack(side='left',fill='x',expand=True)

        HoverHint(self.connection_summary,lambda:product_status.status_text(product_status.connection(self))+' · '+self.connection_summary.cget('text'))
        buttons=ttk.Frame(footer); buttons.grid(row=0,column=1,rowspan=2,sticky='e')

        buttons.columnconfigure(0,weight=1,uniform='transport');buttons.columnconfigure(1,weight=1,uniform='transport')

        self.stop_button=ttk.Button(buttons,text=_ui_tr('정지'),command=self.stop,style='Footer.TButton',width=12,state='disabled'); self.stop_button.grid(row=0,column=0,sticky='ew',padx=(0,4))

        self.start_button=ttk.Button(buttons,text=_ui_tr('▶  시작'),command=self.start,style='Accent.Footer.TButton',width=12); self.start_button.grid(row=0,column=1,sticky='ew',padx=(4,0))

        self.studio_power=StudioPower(self)

        # An unpainted hit area in the bottom-left outer margin. No focus,

        # hover handlers, tooltip, outline or special pointer cursor.

        self.power_hitbox=tk.Frame(root,bg=BG,width=24,height=16,bd=0,highlightthickness=0,takefocus=0,cursor='')

        self.power_hitbox.place(x=0,rely=1,anchor='sw',width=24,height=16)

        self.power_hitbox.bind('<Button-1>',self.studio_power.click)

        self.refresh_slots(); self.update_controls()

        for variable in (self.scope,self.channel,self.source,self.destination,self.mode,self.filter_on,self.strength,self.gain,self.impact,self.bg,self.transient,self.center,self.rear,self.lfe,self.limiter,self.remember_last,self.auto_start):

            variable.trace_add('write',self.schedule_preferences_save)

        self._preferences_ready=True

        self._update_mute_state()

        root.bind('<Configure>',self._root_configured,add='+')

        if self.store.error: root.after(100,lambda:messagebox.showerror(_ui_tr('프리셋 파일 오류'),str(self.store.path)+'\n'+tr(self.store.error)+_ui_tr('\n기존 파일을 보존하기 위해 저장이 차단됩니다.'),parent=root))

        if self.preference_store.error:

            root.after(150,lambda:messagebox.showwarning(_ui_tr('설정 복구'),tr(self.preference_store.error),parent=root))

        if self.config_error:

            root.after(200,lambda:messagebox.showwarning(_ui_tr('기본 설정 오류'),tr(self.config_error)+_ui_tr('\n안전한 기본값으로 실행합니다.'),parent=root))

        if self.device_error: self.status.set(_ui_tr('장치 목록 조회 실패: ')+tr(self.device_error))

        root.after(150,self._initial_process_refresh); root.after(1000,self.tick)
        from windows_hid_events import HidChanges
        self.hid_changes=HidChanges()
        self.hid_events_available=self.profile_watch_enabled and self.hid_changes.start()
        self.profile_watch.event_discovery=self.hid_events_available
        self._last_hid_tick=time.monotonic()
        if self.profile_watch_enabled:root.after(200,self._profile_tick)

        if '--smoke-test' not in sys.argv:self.studio.schedule_initial_read()

    def mute_shortcut_changed(self):

        self.mute_binding=validate_binding(dict(self.mute_binding,enabled=bool(self.mute_enabled.get())))

        self._update_mute_state()

        self.schedule_preferences_save()

    def _update_mute_state(self):

        path=self.studio.binding.snapshot().hid_path
        path_text=path.decode('ascii',errors='ignore') if isinstance(path,bytes) else str(path or '')
        xbox=getattr(self.studio,'xbox_hid_path',None)==path and path is not None
        xbox=xbox or 'vid_1209&pid_0001' in path_text.lower()
        observed_path, macro = getattr(self, '_mute_macro_policy', (None, False))
        macro_blocked = bool(macro and path and observed_path == path and self.studio.controller_connected is not False)
        xbox_blocked = xbox and self.studio.controller_connected is not False
        blocked = xbox_blocked or macro_blocked
        if blocked != getattr(self, '_mute_shortcut_blocked', None):
            self._mute_shortcut_blocked = blocked
            self.mute_check.set_enabled(not blocked)
            self.mute_configure.configure(state='disabled' if blocked else 'normal')
        binding=dict(self.mute_binding,enabled=False) if blocked else self.mute_binding
        if binding!=getattr(self,'_mute_effective_binding',None):
            self.mute_shortcut.configure(binding)
            self._mute_effective_binding=dict(binding)
        if macro_blocked:
            text = ui_text('현재 Studio 프로필의 마이크 버튼 매크로가 우선합니다.',
                           'The active Studio profile’s microphone-button macro takes priority.')
        elif xbox_blocked:
            text = tr(_ui_tr('XBOX 모드에서는 마이크 버튼 키보드매핑을 사용할 수 없습니다.'))
        else:
            text = tr(self.mute_shortcut.status())

        if self.mute_state.get()!=text:self.mute_state.set(text)

    def configure_mute_shortcut(self):

        if self._shortcut_dialog is not None and self._shortcut_dialog.winfo_exists():

            self._shortcut_dialog.lift();return

        dialog=self._shortcut_dialog=tk.Toplevel(self.root)

        dialog.title(_ui_tr('마이크 버튼 키보드매핑'));dialog.configure(bg=BG)

        dialog.transient(self.root);dialog.resizable(False,False)

        dialog.bind('<Map>',lambda event:dialog.after_idle(lambda:apply_windows_titlebar_theme(dialog)) if event.widget is dialog else None,add='+')

        content_box=self.card(dialog);content_box.pack(fill='both',expand=True,padx=PAGE_MARGIN_X,pady=PAGE_MARGIN_Y);content=content_box.content

        ttk.Label(content,text=_ui_tr('단축키'),font=(_ui_tr('맑은 고딕'),11,'bold')).pack(anchor='w',pady=(0,SPACE_LG))

        modifier_row=ttk.Frame(content);modifier_row.pack(fill='x',pady=(0,SPACE_LG))

        variables={key:tk.BooleanVar(value=key in self.mute_binding['modifiers']) for key in MODIFIERS}

        for key,var in variables.items():

            check=CircleCheck(modifier_row,text=key,variable=var,command=lambda:None,

                              background=CARD,foreground=FG,muted=BORDER,accent=ACCENT,disabled=DISABLED)

            check.pack(side='left',padx=(0,SPACE_LG))

        selected=tk.StringVar(value=self.mute_binding['key'])

        choice=ttk.Combobox(content,textvariable=selected,values=list(KEYS),state='readonly',width=24,height=12)

        choice.pack(fill='x',pady=(0,SPACE_LG))

        buttons=ttk.Frame(content);buttons.pack(anchor='center')

        buttons.columnconfigure(0,weight=1,uniform='shortcut_actions')

        buttons.columnconfigure(1,weight=1,uniform='shortcut_actions')

        def dismiss():

            dialog.grab_release();dialog.destroy();self._shortcut_dialog=None

        def apply():

            try:

                candidate=validate_binding(dict(enabled=self.mute_enabled.get(),key=selected.get(),

                                                modifiers=[key for key,var in variables.items() if var.get()]))

            except ValueError as exc:

                messagebox.showerror(_ui_tr('단축키 설정 오류'),tr(str(exc)),parent=dialog);return

            self.mute_binding=candidate;self.mute_key_label.set(binding_label(candidate))

            self.mute_shortcut_changed();dismiss()

        ttk.Button(buttons,text=_ui_tr('취소'),command=dismiss,style='Footer.TButton',width=12).grid(row=0,column=0,sticky='ew',padx=(0,SPACE//2))

        ttk.Button(buttons,text=_ui_tr('적용'),command=apply,style='Accent.Footer.TButton',width=12).grid(row=0,column=1,sticky='ew',padx=(SPACE//2,0))

        dialog.protocol('WM_DELETE_WINDOW',dismiss);dialog.bind('<Escape>',lambda _e:dismiss())

        dialog.update_idletasks()

        x=self.root.winfo_rootx()+max(0,(self.root.winfo_width()-dialog.winfo_reqwidth())//2)

        y=self.root.winfo_rooty()+max(0,(self.root.winfo_height()-dialog.winfo_reqheight())//2)

        dialog.geometry(f'+{x}+{y}');dialog.grab_set();choice.focus_set()

    def change_language(self,event=None):

        code='ko' if self.language_choice.get()=='한국어' else 'en'

        try:

            save_language(code)

            messagebox.showinfo(_ui_tr('언어 변경'),
                                _ui_tr('앱을 다시 시작하면 변경한 언어가 적용됩니다.'),
                                parent=self.root)

        except Exception as exc:

            messagebox.showerror(_ui_tr('저장 실패'),tr(str(exc)),parent=self.root)

    def card(self,parent,inset_y=CARD_INSET_Y):

        return RoundedCard(parent,background=BG,surface=CARD,outline=BORDER,

                           inset_x=CARD_INSET_X,inset_y=inset_y,radius=10)

    def _fit_status_text(self,*_):

        text=self.status.get().replace('\n',' ')

        color=ACCENT if text==_ui_tr('연결된 듀얼센스가 없습니다.') else MUTED

        if str(self.status_label.cget('foreground'))!=color:

            self.status_label.configure(foreground=color)

        width=self.status_label.winfo_width()-4

        if width<=0:return

        font=self._status_small_font if self._status_font.measure(text)>width else self._status_font

        if str(self.status_label.cget('font'))!=str(font):self.status_label.configure(font=font)

        shown=text

        if font.measure(text)>width:

            # Keep the process name and final instructions within the text column.

            def shorten(count):

                left=count//3;right=count-left

                return text[:left]+'…'+(text[-right:] if right else '')

            low,high=0,len(text)

            while low<high:

                count=(low+high+1)//2

                if font.measure(shorten(count))<=width:low=count

                else:high=count-1

            shown=shorten(low) if font.measure('…')<=width else ''

        if self._status_display.get()!=shown:self._status_display.set(shown)
        clipped=shown!=text
        if str(self.status_label.cget('takefocus'))!=str(int(clipped)):
            self.status_label.configure(takefocus=int(clipped),cursor='hand2' if clipped else '')

    def _show_status_details(self,_event=None):
        text=self.status.get()
        if self._status_display.get()==text.replace('\n',' '):return
        messagebox.showinfo(_ui_tr('상태 메시지'),text,parent=self.root)
        return 'break'

    def _update_notice_layout(self):

        if not hasattr(self,'notice_label') or not self.notice_label.winfo_exists(): return

        if self.notice.get(): self.notice_label.grid()

        else: self.notice_label.grid_remove()

    def select_tab(self,index):

        editor = getattr(self, 'studio_settings', None)
        if getattr(editor, 'transfer_locked', False):return
        if self.selected_tab == 2 and index != 2 and (editor.doc.dirty or editor.invalid):
            if not messagebox.askyesno(
                _ui_tr('미적용 Studio 설정'),
                _ui_tr('아직 적용하지 않은 설정이 있습니다. 편집값을 보관한 채 다른 탭으로 이동할까요?'),
                parent=self.root,
            ):
                return

        self.selected_tab=index

        self.tabs.select(index)

        (self.game_page,self.device_page,self.studio_page)[index].tkraise()
        if self.engine: self.engine.diagnostics_enabled=self._diagnostics_visible()

        if index==2:self.studio_settings.open()
        elif (index==0 and hasattr(self,'studio') and self.studio.catalog_invalid
              and self.studio.pico_available and self.studio.profile_path):
            self.studio.discover(allow_running=True,refresh=True,target_device={'path':self.studio.profile_path})

        if index==1 and hasattr(self,'diagnostics_body'):

            self.root.after_idle(self._update_diagnostics,True)

    def filter_help_icon(self,parent,text,background=CARD):

        icon=tk.Canvas(parent,width=17,height=17,bg=background,highlightthickness=0,bd=0,takefocus=0,cursor='question_arrow')

        icon.create_oval(1.5,1.5,15,15,outline='#716b5d')

        icon.create_text(8.5,8,text='?',fill='#8a8374',font=(_ui_tr('맑은 고딕'),8,'bold'))

        icon._filter_help_hint=HoverHint(icon,text)

        return icon

    def section_title(self,parent,key):

        symbol={
            _ui_tr('캡처 모드'):'camera',
            _ui_tr('채널 구성'):'channels',
            _ui_tr('오디오햅틱 세기'):'sliders',
            _ui_tr('오디오햅틱 필터'):'filter',
            _ui_tr('입력 장치'):'input',
            _ui_tr('출력 장치 · DualSense'):'output',
        }[key]

        return SectionTitle(parent,symbol,tr(key),background=CARD,foreground=FG,accent=ACCENT)

    def _root_configured(self,event):

        if event.widget is self.root and self._preferences_ready: self.schedule_preferences_save()

    def capture_channels(self):

        if self.engine: return self.engine.capture_channels

        if self.scope.get()=='process': return CHANNELS[self.channel.get()] or None

        matches=[d for d in self.ds if d['name']==self.source.get() and d.get('isLoopbackDevice')]

        return int(matches[0]['maxInputChannels']) if len(matches)==1 else self.device_channel_cache.get(self.source.get())

    def configured_controls(self):
        return Controls(mode=self.mode.get(),bypass=not self.filter_on.get(),strength=self.strength.get()/100,
            background=self.bg.get(),transient=self.transient.get(),
            rear=self.rear.get(),lfe=self.lfe.get(),center=self.center.get(),
            limiter=LIMITERS[self.limiter.get()],
            gain=self.gain.get()/100,impact=self.impact.get()/100)

    def apply_studio_filter_defaults(self, mode):
        recommended = {1: MIX_FILTER_RECOMMENDED, 2: REPLACE_FILTER_RECOMMENDED}
        if mode not in recommended or not self.follow_studio_filter_defaults:
            return
        current = (self.strength.get() / 100, self.impact.get() / 100)
        target = recommended[mode]
        if not self.filter_on.get() or self.gain.get() != 100 or current not in recommended.values() or current == target:
            return
        self.strength.set(target[0] * 100)
        self.impact.set(target[1] * 100)
        # The profile observer owns route changes. Update control values only.
        self.controls = self._read_controls()
        if self.engine is not None:
            self.engine.controls = self.controls
        self._render_slider_values()

    def edit_filter_controls(self, *, slider=False):
        self.follow_studio_filter_defaults=False
        self.schedule_preferences_save()
        self.update_controls(slider=slider)

    def _read_controls(self):
        controls = self.configured_controls()
        if not controls.bypass:
            controls = replace(controls, background=True, transient=True)
        if CHANNELS[self.channel.get()] in (6, 8):
            controls = replace(controls, rear=True, lfe=True, center=True, limiter='hard')
        return controls

    def update_controls(self, *, slider=False):
        controls=self._read_controls()
        load_error=None
        if (self.engine and not self._stopping and self.studio.rear_control_required()
                and self.engine.studio_live == controls.bypass):
            self.controls = controls
            self.stop(message=('필터 변경으로 Studio 출력 경로가 바뀌었습니다. 다시 시작하세요.'
                               if LANGUAGE == 'ko' else 'The filter changed the Studio output route. Start capture again.'),
                      reason='invalid_route')
            return
        if self.engine and self.engine.controls!=controls:
            previous=self.engine.controls
            if controls.mode=='normal' and not controls.bypass and (previous.bypass or previous.mode!='normal'):
                try:
                    load_signal_filters()
                except Exception as exc:
                    self.filter_on.set(False)
                    controls=replace(controls,bypass=True)
                    load_error=exc
            self.engine.controls=controls
        if controls!=self.controls:self.controls=controls

        if slider and load_error is None:
            self._render_slider_values()
        else:
            self.render()
        if load_error is not None:
            messagebox.showerror(_ui_tr('실행 실패'),str(load_error),parent=self.root)

    def _render_slider_values(self):
        foreground = FG if self.filter_on.get() else DISABLED
        applied=product_status.output(self.engine)
        gain=(self.gain.get()/100 if self.gain_slider.enabled else 1) if not applied else applied[0]
        limited=(applied and applied[1]) or (not applied and not self.gain_slider.enabled and self.gain.get()>100)
        labels = (self.value_label, self.impact_label, self.gain_limit, self.gain_value)
        display = ((f'{self.strength.get():.0f}%', foreground),
                   (f'{self.impact.get():.0f}%', foreground),
                   (ui_text('보호','Limited') if limited else '', None),
                   (f'{gain:g}x', None))
        previous = getattr(self, '_slider_display', None)
        for index, (text, color) in enumerate(display):
            if previous is not None and previous[index] == display[index]:
                continue
            if color is None:
                labels[index].configure(text=text)
            else:
                labels[index].configure(text=text, foreground=color)
        self._slider_display = display

    def _engine_display_state(self):
        engine = self.engine
        return (engine, getattr(engine, 'capture_channels', None),
                getattr(engine, 'capture_format', None), getattr(engine, 'output_name', None),
                getattr(engine, 'capture_endpoint_name', None))

    def render(self):

        self._last_engine_display = self._engine_display_state()
        ch=self.capture_channels(); active=bool(self.engine); filtering=self.filter_on.get()
        gain_allowed = (self.studio.shared_gain_allowed() or
                        (filtering and self.studio.rear_control_required()))
        self.gain_slider.set_enabled(gain_allowed)
        self._render_slider_values()

        native=self.studio.haptics_blocked
        process_scope=self.scope.get()=='process'
        self._refresh_processes_on_capture_change()
        overlay_text=_ui_tr('네이티브 햅틱') if native else _ui_tr('전역 캡처')
        if self.global_capture_overlay.label.cget('text')!=overlay_text:
            self.global_capture_overlay.label.configure(text=overlay_text)
        self.global_capture_overlay.set_visible(not process_scope or native)

        if self.scope.get()=='device' and ch in (2,6,8):

            self.device_channel_cache[self.source.get()]=ch

        opened=getattr(self.engine,'capture_format',None)
        output=getattr(self.engine,'output_name',None)
        target=self.active_process_name if process_scope else getattr(self.engine,'capture_endpoint_name',None)
        state=(ch,active,self._stopping,filtering,native,self.scope.get(),self.channel.get(),self.source.get(),self.destination.get(),opened,output,target,self._process_refresh_running,self.studio.busy,self.studio.operation,self.studio_settings.busy,self._close_requested,power_blocked(self))

        connection=product_status.connection(self)
        applied=product_status.output(self.engine)
        state+=(connection,applied)
        if state==self.last_render: return

        self.last_render=state
        self.studio_settings.refresh_slot_loading()

        choices=[key for key,value in CHANNELS.items() if value in (0,ch)] if self.scope.get()=='device' and ch in (2,6,8) else list(CHANNELS)

        self.channel_choice.configure(values=choices,state='disabled' if active else 'readonly')

        badge=_ui_tr('켜짐') if filtering else _ui_tr('꺼짐')
        if applied and applied[2]:badge=ui_text('적용 중','Active')
        elif active and filtering and not applied:badge=ui_text('준비 중','Starting')
        self.filter_badge.configure(text=badge,foreground=ACCENT if filtering else MUTED)

        for slider in self.filter_widgets: slider.set_enabled(filtering)

        self._update_binding_display()

        for b in self.scope_buttons: b.set_enabled(not active)

        process_selectable=not active and not native and self.scope.get()=='process'
        self.process_sort_box.configure(state='readonly' if process_selectable else 'disabled')

        self.game.configure(state='readonly' if process_selectable else 'disabled')

        self.process_table.state(['!disabled'] if process_selectable else ['disabled'])

        self.refresh_button.configure(state='normal' if process_selectable and not self._process_refresh_running else 'disabled')

        # Startup discovery can queue a start request without disabling the button on each retry.
        studio_blocks_start=self.studio.busy and self.studio.operation!='startup'
        start_disabled=active or studio_blocks_start or self.studio_settings.busy or self._close_requested or power_blocked(self)
        for button,disabled in ((self.load_button,active),(self.start_button,start_disabled),
                                (self.stop_button,not active or self._stopping)):
            if button.instate(['disabled'])!=disabled:
                button.state(['disabled' if disabled else '!disabled'])

        target=target or (_ui_tr('선택한 게임만') if process_scope else _ui_tr('전역 캡처'))
        output=output or self.destination.get()
        output_name=_ui_tr('자동 선택') if output==AUTO else output
        if opened:
            input_name=target if process_scope else target.removesuffix(' [Loopback]')
            summary=(input_name,output_name)
        else:
            summary=(product_status.status_text(connection),target,output_name)
        self.connection_summary.configure(text=' · '.join(summary))

        if self.connection and self.connection.winfo_exists(): self.render_connection()

        if hasattr(self,'studio'): self.studio.render()

    def schedule_preferences_save(self,*_):

        if not self._preferences_ready or self._closing:return

        if self._preferences_job:

            try: self.root.after_cancel(self._preferences_job)

            except tk.TclError: pass

        self._preferences_job=self.root.after(450,self._save_preferences)

    def _preference_snapshot(self):

        data={'remember_last':self.remember_last.get(),'auto_start':self.auto_start.get(),

              'mute_shortcut':dict(self.mute_binding),
              'studio_slots':self.preference_store.data.get('studio_slots',[]),
              'mapping_display_order':self.preference_store.data.get('mapping_display_order',[]),

              'window_width':max(860,self.root.winfo_width()),'window_height':max(860,self.root.winfo_height())}

        if data['remember_last']:

            data.update(scope=self.scope.get(),channels=CHANNELS[self.channel.get()],channel_auto=CHANNELS[self.channel.get()]==0,input=canonical_device(self.source.get()),

                output=canonical_device(self.destination.get()),game_exe=self.game_names.get(self.game.get(),self.desired_game),

                 process_sort=self.process_sort.get(),controls=asdict(self.configured_controls()),
                 follow_studio_filter_defaults=self.follow_studio_filter_defaults)

        return data

    def _save_preferences(self):

        self._preferences_job=None
        if self._preferences_busy:
            self._preferences_pending=True
            return
        try:data=self._preference_snapshot()
        except Exception as exc:
            self.notice.set(_ui_tr('설정 저장 실패: ')+tr(str(exc)))
            self._finish_preferences_flush(str(exc))
            return
        if data==self._saved_preferences:
            self._finish_preferences_flush()
            return
        self._preferences_busy=True

        def write():
            try:self.preference_store.save(data,update_cache=False)
            except Exception as exc:self._preferences_results.put((data,str(exc)))
            else:self._preferences_results.put((data,None))

        try:start_thread(threading.Thread(target=write,name='DS5Light-preferences-save',daemon=True))
        except Exception as exc:self._preferences_results.put((data,str(exc)))
        self.root.after(50,self._poll_preferences_save)

    def _poll_preferences_save(self):
        try:data,error=self._preferences_results.get_nowait()
        except queue.Empty:
            self.root.after(50,self._poll_preferences_save)
            return
        self._preferences_busy=False
        if error is not None:self.notice.set(_ui_tr('설정 저장 실패: ')+tr(error))
        else:self._saved_preferences=data
        if self._preferences_pending:
            self._preferences_pending=False
            if self._preferences_job is not None:
                self.root.after_cancel(self._preferences_job);self._preferences_job=None
            self._save_preferences()
        else:self._finish_preferences_flush(error)

    def _finish_preferences_flush(self,error=None):
        callback,self._preferences_flush=self._preferences_flush,None
        if callback:
            try:
                if error is not None:messagebox.showerror(_ui_tr('설정 저장 실패'),tr(error),parent=self.root)
            finally:callback()

    def flush_preferences(self,on_complete):

        if self._preferences_job:

            try: self.root.after_cancel(self._preferences_job)

            except tk.TclError: pass

            self._preferences_job=None

        self._preferences_flush=on_complete
        self._save_preferences()

    def game_selected(self,event=None):

        self.desired_game=self.game_names.get(self.game.get(),'')

        self._sync_game_preset()

        self._update_process_selection_status()

        self.schedule_preferences_save()

    def process_selected(self,event=None):

        if self.engine: return

        selected=self.process_table.selection()

        if not selected: return

        pid=int(selected[0]); key=next((name for name,value in self.game_map.items() if value==pid),None)

        if key is None: return

        self.game.set(key); self.desired_game=self.game_names.get(key,'')

        self._sync_game_preset()

        self._update_process_selection_status()

        self.schedule_preferences_save()

    def scope_changed(self):

        self._preset_selection=None; self._sync_game_preset(); self._update_process_selection_status(); self.render()



    def _process_selection_hint(self):

        if self.scope.get()!='process' or self.engine or self.game_map.get(self.game.get()) is not None:return ''

        if not self.desired_game or is_excluded_process(self.desired_game):

            return _ui_tr('목록에서 캡처할 프로세스를 선택하세요.')

        count=sum(name.casefold()==self.desired_game.casefold() for name in self.game_names.values())

        if count>1:return ''

        return _ui_tr('게임 실행 후 새로 고침을 눌러 주세요.')



    def _update_process_selection_status(self,base=None):

        # Only replace a selection hint we own, a stopped status or a verified

        # connection-success notice. Never mask audio/HID failures or OFF mode.

        current=self.status.get();owned=current==getattr(self,'_process_hint_message',None)

        hint=self._process_selection_hint()
        connected=_ui_tr('듀얼센스 연결됨');studio_ok=_ui_tr('Studio 연결 확인 완료')

        if not hint:

            if owned:
                previous=getattr(self,'_process_hint_base',_ui_tr('정지'))
                self.status.set(studio_ok if previous==connected and self.studio.controller_connected is not True else previous)

            self._process_hint_message=None

            return

        success=(_ui_tr('Studio 프로필 조회 완료'),studio_ok,connected)

        if base is None:

            if owned:base=getattr(self,'_process_hint_base',_ui_tr('정지'))

            elif current in success:base=current

            elif current==_ui_tr('정지'):base=current

            else:return

        if base in success:
            if self.studio.controller_connected is True:base=connected
            elif base==connected:base=studio_ok

        self._process_hint_base=base

        self._process_hint_message=base+' · '+hint

        if current!=self._process_hint_message:self.status.set(self._process_hint_message)

    def _update_binding_display(self):

        exe=self.game_names.get(self.game.get(),'')

        enabled=bool(exe) and self.scope.get()=='process' and not self.engine

        self.binding_check.set_enabled(enabled)

        if not exe or self.scope.get()!='process':

            self.binding_text.set(''); return

        bound=self.store.bound_slot(exe); selected=self.slot.current()

        if self.auto_apply_game.get() and bound==selected:

            self.binding_text.set(f'→ {bound+1:02d} · '+self.store.slots[bound]['name'][:18])

        else:

            self.binding_text.set(_ui_tr('저장 시 연결') if self.auto_apply_game.get() else _ui_tr('저장 시 연결 해제') if bound is not None else _ui_tr('연결된 프리셋 없음'))

    def _game_identity(self,pid,exe):
        started=next((row.get('started') for row in self._process_snapshot if row['pid']==pid),None)
        return pid,exe.casefold(),started

    def _sync_game_preset(self):

        if self.engine or self._applying_preset: return

        exe=self.game_names.get(self.game.get(),''); pid=self.game_map.get(self.game.get())

        if self.scope.get()!='process' or not exe:

            self.auto_apply_game.set(False); self._preset_selection=None; self._update_binding_display(); return

        identity=self._game_identity(pid,exe)

        if self._preset_selection==identity: return

        self._preset_selection=identity

        index=self.store.bound_slot(exe)

        self.auto_apply_game.set(index is not None)

        if index is not None: self._apply_slot(index,automatic=True)

        self._update_binding_display()

    def auto_start_changed(self):

        if self.auto_start.get() and not self.remember_last.get(): self.remember_last.set(True)

        self.schedule_preferences_save()

    def scroll_processes_to_top(self):

        self.process_table.yview_moveto(0)

    def process_sort_changed(self,event=None):

        self.sort_processes(PROCESS_SORTS.get(self.process_sort_label.get(),'audio'))

    def sort_processes(self,sort):
        if self.process_table.instate(['disabled']):return
        self.process_sort.set(sort)
        self.process_sort_label.set(next(label for label,key in PROCESS_SORTS.items() if key==sort))

        self.render_games()

        self.scroll_processes_to_top()

        self.schedule_preferences_save()

    def render_games(self,new_snapshot=None):
        old_key=self.game.get()
        old_pid=self.game_map.get(old_key)
        old_process=next((r for r in self._process_snapshot if r['pid']==old_pid),None)
        if new_snapshot is not None:self._process_snapshot=new_snapshot

        rows=[row for row in self._process_snapshot if row['pid']!=os.getpid() and not is_excluded_process(row['name'])]

        if self.process_sort.get()=='cpu':

            rows.sort(key=lambda row:(row['cpu'] is not None,row['cpu'] if row['cpu'] is not None else -1,row['started'] or 0,row['pid']),reverse=True)

        elif self.process_sort.get()=='audio':

            priority={'playing':3,'active':2,'unknown':1,'inactive':0}

            rows.sort(key=lambda row:(priority.get(row.get('audio','unknown'),1),row['started'] or 0),reverse=True)

        elif self.process_sort.get()=='name':

            rows.sort(key=lambda row:(row['name'].casefold(),row['pid']))

        else:

            rows.sort(key=lambda row:(row['started'] or 0,row['pid']),reverse=True)

        self.game_map.clear(); self.game_names.clear(); values=[]

        for row in rows:

            if row['pid']==os.getpid(): continue

            cpu='—' if row['cpu'] is None else f"{row['cpu']:.1f}%"

            started=self._process_sampler.started_label(row['started'])

            key=f"{row['name']} · CPU {cpu} · {started} · PID {row['pid']}"

            self.game_map[key]=row['pid']; self.game_names[key]=row['name']; values.append(key)

        self.game.configure(values=values)

        self.process_table.delete(*self.process_table.get_children())

        rows_by_pid={row['pid']:row for row in rows}

        live_keys={(row['pid'],row['started']) for row in rows}

        self.process_dot_colors={key:value for key,value in self.process_dot_colors.items() if key in live_keys}

        previous_color=None

        for key,pid in self.game_map.items():

            row=rows_by_pid.get(pid)

            if row is None: continue

            cpu='—' if row['cpu'] is None else f"{row['cpu']:.1f}%"

            identity=(pid,row['started'])

            if identity not in self.process_dot_colors:

                self.process_dot_colors[identity]=self._dot_random.choice([i for i in range(len(self.process_dots)) if i!=previous_color])

            color_index=self.process_dot_colors[identity]; previous_color=color_index

            self.process_table.insert('', 'end', iid=str(pid),text='  '+row['name'],values=(AUDIO_STATES.get(row.get('audio','unknown'),AUDIO_STATES['unknown']),cpu,self._process_sampler.started_label(row['started'])),

                                      image=self.process_dots[color_index],tags=('process',))

        current_process=rows_by_pid.get(old_pid)
        selected=None
        if (old_process and current_process and old_process['name'].casefold()==current_process['name'].casefold()
                and old_process['started']==current_process['started']
                and (new_snapshot is None or old_process['started'] is not None)):
            selected=next((key for key,pid in self.game_map.items() if pid==old_pid),None)

        if old_pid is None and self.desired_game:

            pid=match_game(self.desired_game,[(self.game_names[key],value) for key,value in self.game_map.items()])

            selected=next((key for key,value in self.game_map.items() if value==pid),None)

        if self.game.get()!=(selected or ''):self.game.set(selected or '')

        if selected and self.game_map.get(selected) is not None:

            self.process_table.selection_set(str(self.game_map[selected])); self.process_table.focus(str(self.game_map[selected]))

        else:

            self.process_table.selection_remove(*self.process_table.selection())

        if selected: self.desired_game=self.game_names[selected]

        self._update_process_selection_status()

        self._sync_game_preset()

    def _refresh_processes_on_capture_change(self):
        profile=self.studio.observed_profile or {}
        key=(self.studio.auto_haptics_mode,self.studio.profile_path,profile.get('index'),self.scope.get())
        previous=getattr(self,'_process_capture_key',None)
        self._process_capture_key=key
        if (previous is not None and previous!=key
                and getattr(self,'_initial_process_refresh_done',False)
                and key[0] in (1,2) and key[3]=='process' and not self.engine):
            self.refresh_games()

    def _initial_process_refresh(self):
        if self._closing or self._close_requested:return
        if self.studio.auto_haptics_mode is None and ((self.studio.startup_id is not None and self.studio.initial_deadline is None) or self.studio.operation in ('discover','startup')):
            self.root.after(150,self._initial_process_refresh)
            return
        self._initial_process_refresh_done=True
        if self.scope.get()=='device':
            if (not self._auto_start_attempted and not self.studio.haptics_blocked
                    and self.auto_start.get() and '--smoke-test' not in sys.argv):
                self._auto_start_attempted=True
                if self.controls.mode=='normal':
                    self.start()
                else:
                    self.status.set(_ui_tr('자동 시작을 건너뛰었습니다 · 퓨어 모드는 현재 지원하지 않습니다.'))
            return
        self.refresh_games(initial=True)

    def refresh_games(self,initial=False):

        if self.studio.haptics_blocked:
            if initial:self._auto_start_attempted=True
            return

        self.scroll_processes_to_top()

        if self._process_refresh_running: return

        self._process_refresh_running=True

        self.refresh_button.configure(state='disabled')

        def collect():

            try: result=self._process_sampler.snapshot(cpu_interval=.25); error=None

            except Exception as exc: result=None; error=exc

            self._refresh_results.put(("games",result,error,initial))

        try:start_thread(threading.Thread(target=collect,daemon=True))
        except Exception as exc:self._refresh_results.put(("games",None,exc,initial))

    def _finish_game_refresh(self,rows,error,initial):

        self._process_refresh_running=False
        if self.studio.haptics_blocked:
            if initial:self._auto_start_attempted=True
            return

        if error:

            self.refresh_button.configure(state='normal' if self.scope.get()=='process' and not self.engine else 'disabled')

            self.status.set(_ui_tr('게임 목록 조회 실패: ')+tr(str(error)))

        else:

            self.render_games(rows)


            if self.scope.get()=='process' and not self.engine: self.refresh_button.configure(state='normal')

        self.scroll_processes_to_top()

        if initial and not self._auto_start_attempted:

            self._auto_start_attempted=True

            if self.auto_start.get() and '--smoke-test' not in sys.argv:

                if error and self.scope.get()=='process':

                    self.status.set(_ui_tr('자동 시작을 건너뛰었습니다 · 프로세스 목록을 확인하세요.'))

                elif self.controls.mode!='normal':

                    self.status.set(_ui_tr('자동 시작을 건너뛰었습니다 · 퓨어 모드는 현재 지원하지 않습니다.'))

                elif self.scope.get()=='process' and not self.game.get():

                    self.status.set(_ui_tr('자동 시작을 건너뛰었습니다 · 저장된 게임이 실행 중인지 확인하세요.'))

                else:

                    self.root.after(100,self.start)

    def use_recovered_pico_output(self, row):
        if self.destination.get() != AUTO:
            self.destination.set(row['name'])
        self.refresh_devices()

    def refresh_devices(self):

        if getattr(self,'_device_refresh_running',False): return

        self._device_refresh_running=True

        for button in getattr(self,'device_refresh_buttons',[]):

            if button.winfo_exists(): button.configure(state='disabled')

        def collect():

            try: result=devices(); error=None

            except Exception as exc: result=None; error=exc

            self._refresh_results.put(("devices",result,error))

        try:start_thread(threading.Thread(target=collect,daemon=True))
        except Exception as exc:self._refresh_results.put(("devices",None,exc))

    def _finish_device_refresh(self,rows,error):

        self._device_refresh_running=False

        if error:

            self.status.set(_ui_tr('장치 목록 조회 실패: ')+tr(str(error)))

        else:

            self._diagnostics_support=None
            update_diagnostics_button(self)
            self.ds=rows

            self.inputs=[AUTO]+[d['name'] for d in rows if d.get('isLoopbackDevice') and not any(name in d['name'].lower() for name in ('dualsense','studio xinput experiment'))]

            self.outputs=[AUTO]+[d['name'] for d in rows if d['maxOutputChannels']>=4 and not d.get('isLoopbackDevice')]

            if self.source.get() not in self.inputs: self.source.set(AUTO)

            # Keep an explicitly selected missing output instead of silently routing elsewhere.

            if self.connection and self.connection.winfo_exists():

                if 'source' in self.conn_widgets: self.conn_widgets['source'].configure(values=self.inputs)

                if 'output' in self.conn_widgets: self.conn_widgets['output'].configure(values=self.outputs)

            self.status.set(_ui_tr('장치 목록을 갱신했습니다.'))
            if getattr(self,'_edge_audio_recheck',False):
                self._edge_audio_recheck=False
                requested=None if self.destination.get()==AUTO else self.destination.get()
                if self.studio.binding.output(rows,requested) is None:
                    self.open_connection()
                    self.status.set(_ui_tr('Edge USB 재연결 후 같은 Pico의 4채널 출력을 선택하세요.'))

        for button in getattr(self,'device_refresh_buttons',[]):

            if button.winfo_exists(): button.configure(state='normal')

    def _diagnostics_visible(self):

        return (self.selected_tab==1 and self.root.state() not in ('iconic','withdrawn')

                and self.device_page.winfo_exists() and self.device_page.winfo_viewable())

    def _schedule_diagnostic_spacing(self,event=None):

        if self._diagnostic_spacing_job is None and not self._closing:

            self._diagnostic_spacing_job=self.root.after_idle(self._fit_diagnostic_spacing)

    def _fit_diagnostic_spacing(self):

        self._diagnostic_spacing_job=None

        if not self._diagnostics_visible():return

        self.diagnostics_body.fit_text()

    def _update_diagnostics(self,fit_on_entry=False):

        # Reuse the main one-second tick. Never compute percentiles in a hidden tab.

        if not self._diagnostics_visible(): return

        if not self.engine:

            text=_ui_tr('오디오 엔진이 정지 상태입니다.')
            if getattr(self,'_last_studio_route',None):
                text+='\n'+self._last_studio_route

        else:

            stats=self.engine.stats(); dsp=stats.get('dsp_ms',{}); latency=stats.get('stream_latency',{})

            timing=stats.get('latency_ms',{});buffer=stats.get('capture_buffer',{})

            def milliseconds(value):return '—' if value is None else f'{value*1000:.1f} ms'

            def timing_text(key):

                values=timing.get(key,{})

                return f"{values['p50']:.1f} / {values['p95']:.1f} / {values['max']:.1f} ms" if values else '—'

            health=stats.get('health',{}); seconds=health.get('seconds',0)

            status=stats.get('status','')

            if self.active_process_name and status.startswith(_ui_tr('지정 프로세스 PID ')):

                status=status.replace(_ui_tr('지정 프로세스 PID ')+str(self.active_process_pid),_ui_tr('지정 프로세스 · ')+self.active_process_name,1)

            lines=[_ui_tr('전송 상태: ')+tr(health.get('label','—'))+' · '+tr(status),_ui_tr('처리 블록: ')+str(stats.get('blocks',0))+_ui_tr(' · 오류: ')+str(stats.get('errors',0)),

                _ui_tr('DSP 지연 p50/p95/p99/max: ')+f"{dsp.get('p50',0):.2f} / {dsp.get('p95',0):.2f} / {dsp.get('p99',0):.2f} / {dsp.get('max',0):.2f} ms",

                _ui_tr('드라이버 보고 입력/출력: ')+milliseconds(latency.get('input_s'))+' / '+milliseconds(latency.get('output_s')),

                _ui_tr('PC 대기 p50/p95/max: ')+timing_text('pc_queue_ms'),

                _ui_tr('캡처 → 출력 호출 p50/p95/max: ')+timing_text('capture_to_output_call_ms'),

                _ui_tr('출력 호출 대기 p50/p95/max: ')+timing_text('output_write_wait_ms'),

                _ui_tr('최근 손실/오래된 패킷: ')+(f"{health.get('drops',0)} / {health.get('stale',0)} ({seconds:.1f}s)" if seconds else '—'),

                _ui_tr('입력 피크: ')+f"{stats.get('peak',0)*100:.1f}% · "+_ui_tr('재연결: ')+str(stats.get('reconnect_count',0)),

                _ui_tr('햅틱 세기: ')+f"{self.gain_value.cget('text')} · "+_ui_tr('출력 제한 샘플: ')+str(stats.get('output_limited_samples',0))]

            live = stats.get('studio_live')
            if live:
                for label, key in ((_ui_tr('Rear 큐 → 렌더'), 'queue_to_render_ms'), (_ui_tr('Rear WASAPI 쓰기'), 'write_ms')):
                    values = live.get(key)
                    if values:
                        p50, p95, maximum = values
                        lines.append(f'{label} p50/p95/max · {p50:.1f} / {p95:.1f} / {maximum:.1f} ms')
            opened=stats.get('capture_format')
            requested=stats.get('requested_channels',0)
            if opened:
                lines.append(_ui_tr('요청 채널 {request} · 열린 형식 {channels}ch / {rate} Hz').format(
                    request=requested if stats.get('process_pid') and requested else _ui_tr('자동 선택'),
                    channels=opened[0],rate=opened[1]))
                if stats.get('process_pid') and opened[0]!=capture_candidates(requested,stats.get('channel_hint'))[0]:
                    lines.append(_ui_tr('지원하지 않는 형식에서 다음 프로세스 캡처 후보로 전환했습니다.'))
                if not stats.get('mix_supported',True):
                    lines.append(_ui_tr('입력 채널 배치 미확인 · 첫 스테레오 쌍 사용'))
            signal=stats.get('capture_signal')
            if signal:
                levels=' / '.join('−∞' if level is None else f'{level:.0f}' for level in signal['rms_dbfs'])
                lines.append(_ui_tr('원본 채널 RMS (dBFS) · ')+levels)
                lines.append(_ui_tr('전체 범위 도달 샘플 · ')+
                             ' / '.join(str(count) for count in signal['clipped']))
                if signal['duplicates']:
                    lines.append(_ui_tr('동일 PCM 채널 · ')+
                                 ', '.join(f'CH{left}=CH{right}' for left,right in signal['duplicates']))
                if signal['correlation']:
                    left,right,value=signal['correlation']
                    lines.append(_ui_tr('가장 높은 절대 상관 · ')+f'CH{left}/CH{right} {value:+.2f}')
            if live is not None:
                lines.extend(tr(value) for key in ('route_status','restore_status','restore_detail') if (value:=live.get(key)))
                lines.append(_ui_tr('Studio 프레임 · 큐 등록 / WASAPI 제출: ')
                             + f"{live['queued_frames']} / {live['submitted_frames']} · "
                             + _ui_tr('승인 갱신: ') + str(live['renewals']))
                target = live.get('adaptive_gain_target_percent')
                if target is not None:
                    lines.append(_ui_tr('적응 PC 게인 목표: {gain}%').format(gain=target))

            if buffer:

                lines.append(_ui_tr('PC 수신 버퍼: ')+f"{buffer['buffer_ms']:.1f} ms · "+_ui_tr('시작 시 폐기 프레임: ')+str(buffer['prefill_discarded_frames'])+

                             ' · '+_ui_tr('캡처 시각 오류: ')+str(buffer['timestamp_errors']))

                if 'app_lost_frames' in buffer:
                    helper_loss = buffer['helper_lost_frames']
                    lines.append(_ui_tr('누락 프레임 · 캡처 도우미 {helper} / 앱 대기열 {app} · Windows 불연속 {events}회').format(
                        helper='—' if helper_loss is None else helper_loss,
                        app=buffer['app_lost_frames'], events=buffer['discontinuities']))

            if stats.get('capture_timing_source')=='device_queue_estimate':

                lines.append(_ui_tr('장치 전체: 큐 길이 기반 추정 · 하드웨어 시각/손실 횟수 미계측'))

            lines.append(_ui_tr('PC 내부 계측 · USB 이후 지연 미측정'))

            text='\n'.join(lines)

        if text!=self._diagnostics_text:

            self.diagnostics_body.set_text(text);self._diagnostics_text=text

        elif fit_on_entry:
            self._schedule_diagnostic_spacing()

    def refresh_slots(self,index=0):

        self.slot.configure(values=[f'{i+1:02d} · '+(item['name'] if item else _ui_tr('빈 슬롯')) for i,item in enumerate(self.store.slots)]); self.slot.current(index)

    def slot_selected(self,event=None):

        item=self.store.slots[self.slot.current()]; self.slot_name.set(item['name'] if item else _ui_tr('게임 설정'))

        self._update_binding_display()

    def save_prompt(self):
        if self.file_save_busy or self._close_requested:return

        name=simpledialog.askstring(_ui_tr('프리셋 저장'),tr(_ui_tr('{0}번 슬롯 이름\n저장하면 해당 슬롯의 설정을 교체합니다.').format(f'{self.slot.current() + 1:02d}')),initialvalue=self.slot_name.get(),parent=self.root)

        if name is not None: self.slot_name.set(name.strip()); self.save_slot()

    def save_slot(self):
        if self.file_save_busy or self._close_requested:return

        try:

            self.update_controls(); i=self.slot.current()

            exe=self.game_names.get(self.game.get()) if self.scope.get()=='process' else None

            value=dict(name=self.slot_name.get(),game_exe=self.game_names.get(self.game.get(),self.desired_game),
                       scope=self.scope.get(),channels=CHANNELS[self.channel.get()],input=canonical_device(self.source.get()),
                       output=canonical_device(self.destination.get()),controls=asdict(self.configured_controls()))
            auto_apply=self.auto_apply_game.get() if exe else None
            pending_store=copy(self.store)

            def saved():
                self.store.slots=pending_store.slots
                self.store.bindings=pending_store.bindings
                self.refresh_slots(self.slot.current());self._update_binding_display()
                self.notice.set(_ui_tr('{0}번 저장됨 · ').format(f'{i + 1:02d}')+value['name'])

            self.save_file(lambda:pending_store.save(i,value,bind_game=exe,auto_apply=auto_apply),
                           _ui_tr('프리셋 저장 실패'),saved)

        except Exception as exc: messagebox.showerror(_ui_tr('프리셋 저장 실패'),tr(str(exc)),parent=self.root)

    def save_file(self,operation,error_title,on_saved=None):
        if self._close_requested:return
        if self.file_save_busy:
            messagebox.showerror(error_title,_ui_tr('이전 파일 저장이 끝난 후 다시 시도하세요.'),parent=self.root)
            return
        self.file_save_busy=True
        self.game_save_button.state(['disabled'])
        result=queue.SimpleQueue()

        def write():
            try:operation()
            except Exception as exc:result.put(str(exc))
            else:result.put(None)

        def poll():
            try:error=result.get_nowait()
            except queue.Empty:
                self.root.after(50,poll)
                return
            try:
                if error is not None:messagebox.showerror(error_title,tr(error),parent=self.root)
                elif on_saved:on_saved()
            finally:
                self.file_save_busy=False
                self.game_save_button.state(['!disabled'])
                done,self._after_file_save=self._after_file_save,None
                if done:done()

        try:start_thread(threading.Thread(target=write,name='DS5Light-file-save',daemon=True))
        except Exception as exc:result.put(str(exc))
        self.root.after(50,poll)

    def load_slot(self):

        if self.engine: return

        self._apply_slot(self.slot.current())

    @staticmethod
    def _slider_gain(gain):
        return max(1,min(int(HAPTIC_GAIN_MAX),int(gain+.5)))

    @classmethod
    def _legacy_gain_notice(cls,gain):
        actual=cls._slider_gain(gain)
        if gain==actual:return ''
        if LANGUAGE=='ko':
            return f'저장된 오디오햅틱 세기를 {gain:g}x에서 {actual}x로 조정했습니다.'
        return f'Audio haptics strength adjusted from {gain:g}x to {actual}x.'

    def _apply_slot(self,index,automatic=False):

        if self.engine: return

        item=self.store.slots[index]

        if item is None: self.notice.set(_ui_tr('빈 슬롯입니다. 설정을 맞춘 뒤 저장을 누르세요.')); return

        self._applying_preset=True

        try:

            self.slot.current(index)

            if not automatic:

                self.desired_game=item['game_exe']; self.game.set(''); self.scope.set(item['scope'])

                self.source.set(display_device(item['input'])); self.destination.set(display_device(item['output']))

            self.channel.set(next(k for k,v in CHANNELS.items() if v==item['channels']))

            c=Controls(**item['controls'])

            self.follow_studio_filter_defaults=False
            self.mode.set('normal'); self.filter_on.set(not c.bypass); self.strength.set(c.strength*100)
            self.gain.set(self._slider_gain(c.gain)*100); self.impact.set(c.impact*100)

            self.bg.set(c.background); self.transient.set(c.transient); self.rear.set(c.rear); self.lfe.set(c.lfe); self.center.set(c.center)

            self.limiter.set(next(k for k,v in LIMITERS.items() if v==c.limiter)); self.slot_name.set(item['name'])

            if not automatic: self.render_games()

            exe=self.game_names.get(self.game.get(),'')

            self.auto_apply_game.set(self.store.bound_slot(exe)==index)

            self._preset_selection=self._game_identity(self.game_map.get(self.game.get()),exe) if exe else None

            self.update_controls(); self._update_binding_display()

            notice=(_ui_tr('자동 불러옴 · ') if automatic else _ui_tr('불러옴 · '))+item['name']
            adjustment=self._legacy_gain_notice(c.gain)
            self.notice.set(notice+(' · '+adjustment if adjustment else ''))

        finally: self._applying_preset=False

        if (self.scope.get()=='device' and self.source.get() not in self.inputs) or self.destination.get() not in self.outputs:

            self.status.set(_ui_tr('저장한 장치가 없습니다. 연결 설정에서 직접 선택하세요.'))

    def open_connection(self):

        self.select_tab(1)

        self.render_connection()

    def render_connection(self):

        active=bool(self.engine)

        for key,w in self.conn_widgets.items():

            enabled=not active and (key=='output' or key=='source' and self.scope.get()=='device' or key=='channel')

            if key=='channel':

                ch=self.capture_channels()

                w.configure(values=[key for key,value in CHANNELS.items() if value in (0,ch)] if self.scope.get()=='device' and ch in (2,6,8) else list(CHANNELS))

                enabled=enabled

            w.configure(state='readonly' if enabled else 'disabled')

    def _run_route(self):

        scope=self.scope.get();pid=self.game_map.get(self.game.get()) if scope=='process' else None

        started=next((row.get('started') for row in self._process_snapshot if row['pid']==pid),None) if pid else None

        return (scope,pid,started,self.source.get(),self.destination.get(),self.channel.get())

    def start(self,automatic=False):

        if power_blocked(self):return
        if getattr(self,'device_diagnostics',None) is not None:return

        if self.engine or self._closing or self._close_requested or self.studio_settings.busy:return

        route=self._run_route()

        if automatic:

            if not self.run_intent.can_resume(route):return

        if route[0]=='process' and not route[1] and not self.studio.haptics_blocked:
            self.run_intent.stop('invalid_route')
            self.status.set(_ui_tr('게임을 실행하고 새로 고침 후 실제 게임 exe를 선택하세요.'))
            self.select_tab(0)
            if self.process_table.winfo_viewable():self.process_table.focus_set()
            return
        if not automatic:self.run_intent.request(route)

        self.studio.check_before_start(self._start_after_profile_check)



    def _start_after_profile_check(self, hid_rows=None):

        if power_blocked(self):return
        if getattr(self,'device_diagnostics',None) is not None:return

        if (self.engine or self._closing or self._close_requested or self.studio_settings.busy
                or self.studio.busy or not self.run_intent.requested):return
        route=self._run_route()
        if route!=self.run_intent.route:
            self.run_intent.stop('route_changed')
            self.status.set(_ui_tr('캡처 대상 또는 장치 설정이 변경되었습니다. 다시 시작하세요.'))
            return

        if self.studio.native_mix_conflict():
            self.run_intent.stop('invalid_route')
            self.status.set(tr('Mix 네이티브 햅틱 혼합을 쓰려면 햅틱 입력 채널을 앞 채널(Front)로 변경하세요.'))
            self.last_render=None;self.render();return

        exclusive=self.studio.rear_control_required() and self.filter_on.get()
        if self.scope.get()=='device' and self.source.get() not in self.inputs:

            self.run_intent.stop('invalid_route')

            if exclusive:
                self.open_connection()
                self.status.set(_ui_tr('Studio 독점 출력 시작 실패 · 입출력 장치를 확인하세요.'))
                return
            messagebox.showerror(_ui_tr('장치 선택'),_ui_tr('설정·진단에서 입력 장치와 출력 장치를 선택하세요.'),parent=self.root); return

        pid=self.game_map.get(self.game.get()) if self.scope.get()=='process' else None

        if self.scope.get()=='process' and not pid:

            self.run_intent.stop('invalid_route')

            messagebox.showerror(_ui_tr('게임 선택'),_ui_tr('게임을 실행하고 새로 고침 후 실제 게임 exe를 선택하세요.'),parent=self.root); return

        row=next((item for item in self._process_snapshot if item['pid']==pid),None) if pid else None

        started=row['started'] if row else None

        if pid and self._process_sampler.is_running(pid,started) is False:

            self.run_intent.stop('process_exit')

            self.status.set(_ui_tr('선택한 프로세스가 종료되었거나 변경되었습니다. 새로 고침 후 선택하세요.')); return

        from output_debug import record
        record('start_output_check', self.ds, self.studio.binding, self.destination.get())
        requested=None if self.destination.get()==AUTO else self.destination.get()
        binding=self.studio.binding
        def selected_output(rows):
            if (requested is not None and requested!=binding.snapshot().endpoint_name
                    and not any(r.get('name')==requested and r.get('maxOutputChannels',0)>=4
                                and not r.get('isLoopbackDevice') for r in rows)):
                return None
            return binding.output(rows,requested)
        if selected_output(self.ds) is None:
            if hid_rows is not None and requested is None and binding.snapshot().require_output_identity:
                self.run_intent.stop('invalid_route')
                self.open_connection()
                self.status.set(_ui_tr('Edge USB 재연결 후 같은 Pico의 4채널 출력을 선택하세요.'))
                return
            matches=[d for d in self.ds if (d.get('name')==requested if requested is not None else 'dualsense' in d.get('name','').lower()) and d.get('maxOutputChannels',0)>=4 and not d.get('isLoopbackDevice')]
            identity=binding.snapshot()
            eligible=(len(matches)==1 and matches[0].get('endpoint_id') and identity.hid_path)
            if hid_rows is None:
                generation=self.run_intent.generation
                if getattr(self,'_pair_lookup_pending',False) and self._pair_lookup_generation==generation:return
                self._pair_lookup_pending=True
                self._pair_lookup_generation=generation
                results=queue.SimpleQueue()
                lookup_deadline=time.monotonic()+10
                def collect_pair():
                    from studio_slots import devices as studio_devices
                    try: rows=studio_devices()
                    except Exception: rows=[]
                    refreshed=None
                    error=None
                    try:
                        retry_until=time.monotonic()+8
                        delay=0
                        while True:
                            time.sleep(delay)
                            if (self._closing or self._close_requested or not self.run_intent.requested
                                    or self.run_intent.generation!=generation or time.monotonic()>=lookup_deadline):break
                            try:
                                refreshed=devices()
                                error=None
                            except (OSError,RuntimeError) as exc:
                                error=str(exc)
                            else:
                                if selected_output(refreshed) is not None:break
                            remaining=retry_until-time.monotonic()
                            if remaining<=0:break
                            delay=min(1,delay*2 or .3,remaining)
                    except Exception as exc:
                        error=str(exc)
                    finally:
                        results.put((rows,refreshed,error))
                def finish_pair():
                    if self._pair_lookup_generation!=generation:return
                    if self._closing or self._close_requested:
                        self._pair_lookup_pending=False;return
                    try: rows,refreshed,error=results.get_nowait()
                    except queue.Empty:
                        if time.monotonic()<lookup_deadline:
                            self.root.after(50,finish_pair)
                            return
                        rows,refreshed,error=[],None,_ui_tr('시간 초과')
                    self._pair_lookup_pending=False
                    if error and self.run_intent.generation==generation:
                        self.run_intent.stop('output_lookup_error')
                        self.status.set(_ui_tr('장치 목록 조회 실패: ')+tr(error))
                        self.render()
                        return
                    if binding.snapshot()==identity and self.run_intent.requested and self.run_intent.generation==generation:
                        if refreshed is not None:self.ds=refreshed
                        self._start_after_profile_check(rows)
                try:start_thread(threading.Thread(target=collect_pair,daemon=True))
                except Exception as exc:results.put(([],None,str(exc)))
                self.root.after(50,finish_pair)
                return
            if not eligible:
                self.run_intent.stop('invalid_route')
                self.open_connection()
                if binding.output_issue(self.ds)=='stereo':
                    self.status.set(_ui_tr('듀얼센스 출력이 2채널입니다. Windows 소리 설정에서 4채널로 구성하세요.'))
                    return
                if exclusive:
                    self.status.set(_ui_tr('Studio 독점 출력 시작 실패 · 같은 Pico의 4채널 출력을 선택하세요.'))
                    return
                if not any(d.get('maxOutputChannels',0)>=4 and not d.get('isLoopbackDevice') for d in self.ds):
                    messagebox.showerror(_ui_tr('출력 확인'),_ui_tr('Windows에서 듀얼센스 오디오 출력을 찾지 못했습니다. Pico USB 연결과 Windows 소리 설정을 확인하세요.'),parent=self.root);return
                messagebox.showerror(_ui_tr('출력 확인'),_ui_tr('선택한 출력을 안전하게 식별할 수 없습니다. 장치 이름을 구분하고 새로 고침하세요.'),parent=self.root);return
            generation=self.run_intent.generation
            accepted=messagebox.askyesno(_ui_tr('출력 확인'),_ui_tr('선택한 출력이 현재 Pico의 듀얼센스 오디오 장치인지 확인하세요. 이 출력으로 연결할까요?')+'\n'+matches[0]['name'],parent=self.root)
            if self.run_intent.generation!=generation or self._close_requested:return
            if route!=self._run_route() or identity!=binding.snapshot():
                self.run_intent.stop('route_changed')
                self.status.set(_ui_tr('캡처 대상 또는 장치 설정이 변경되었습니다. 다시 시작하세요.'))
                return
            if not accepted:
                self.run_intent.stop('output_confirmation_cancelled');return
            if not binding.confirm_output(matches[0],allow_container_mismatch=True,expected_identity=identity):
                self.run_intent.stop('invalid_route');return
        self.update_controls()

        candidate=Engine(None if self.source.get()==AUTO else self.source.get(),None if self.destination.get()==AUTO else self.destination.get(),self.controls,process_pid=pid,process_channels=CHANNELS[self.channel.get()],binding=self.studio.binding)
        candidate.front_only=self.studio.legacy_output_front_only()
        candidate.allow_shared_gain=self.studio.shared_gain_allowed()
        candidate.studio_live=exclusive
        candidate.studio_adaptive_gain=candidate.studio_live and '--studio-adaptive-gain' in sys.argv

        try:

            candidate.start(); self.engine=candidate;self.run_intent.profile_paused=False

            if pid:

                self.active_process_pid=pid

                self.active_process_name=Path(self.game_names.get(self.game.get(),'')).stem or self.game_names.get(self.game.get(),'')

                self.active_process_started=started

                self.next_process_check=time.monotonic()+self.process_check_interval

            self.studio.discover(allow_running=True,after_start=True)

            self.status.set(_ui_tr('연결 중…')); self.render()

        except Exception as exc:

            record('start_failed', self.ds, self.studio.binding, self.destination.get(), error=exc)
            self.run_intent.stop('start_error')

            if exclusive:
                self.status.set(_ui_tr('Studio 독점 출력 시작 실패 · ')+tr(str(exc)))
            else:
                messagebox.showerror(_ui_tr('시작 실패'),tr(str(exc)),parent=self.root)

    def _finish_stop(self,message=None):

        output=getattr(self.engine,'_studio_output',None)
        message=message or _ui_tr('정지')
        if output is not None:
            self._last_studio_route=' · '.join(tr(value) for value in
                (output.route_status,output.restore_status,output.restore_detail) if value)
            if output.restore_status=='Studio 경로 복구 미확인':
                message+=' · '+tr(output.restore_status)
        self.engine=None; self._stopping=False

        self._reconnect_wait_engine=None;self._reconnect_wait_since=None

        self.active_process_pid=None; self.active_process_started=None; self.active_process_name=None

        self.status.set(message); self.render()

        callbacks,self._stop_callbacks=self._stop_callbacks,[]

        self._stop_message=None

        for callback in callbacks: callback()

    def stop(self,on_complete=None,message=None,reason='manual'):

        self.run_intent.stop(reason)

        self._reconnect_wait_engine=None;self._reconnect_wait_since=None

        if reason!='profile_off':self.studio._start_callback=None

        if on_complete is not None: self._stop_callbacks.append(on_complete)

        if message is not None: self._stop_message=message

        if self._stopping: return False

        if not self.engine:

            self._finish_stop(self._stop_message); return True

        self._stopping=True

        engine=self.engine; engine.stop_event.set()

        self.status.set(_ui_tr('정지 중…')); self.render()

        def shutdown():

            try: self._stop_results.put((engine,engine.stop(),None))

            except Exception as exc: self._stop_results.put((engine,False,str(exc)))

        try:start_thread(threading.Thread(target=shutdown,daemon=True))
        except Exception as exc:self._stop_results.put((engine,False,str(exc)))

        self.root.after(100,self._poll_stop)

        return False

    def _poll_stop(self):

        try: engine,stopped,error=self._stop_results.get_nowait()

        except queue.Empty:

            self.root.after(100,self._poll_stop); return

        if engine is not self.engine: return

        if stopped:

            self._finish_stop(self._stop_message)

        else:

            self._stopping=False; self._next_stop_retry=time.monotonic()+5

            self.status.set(_ui_tr('정지 대기 중 · 드라이버 응답을 기다립니다.')+((' · '+error) if error else ''))

            self.render()

    def _external_profile(self,result):

        profile=result['profile'];path=result['path'];old=self.studio.observed_profile
        previous_path=self.studio.profile_path
        reconnect=bool(result.get('recovered') or previous_path is not None and previous_path!=path
                       or not self.studio.pico_available)
        catalog_revision=profile.get('catalog_revision')
        last_catalog=getattr(self.studio,'observed_catalog_revision',None)
        catalog_marker=(path,catalog_revision) if catalog_revision is not None else None
        catalog_changed=bool(catalog_marker is not None and last_catalog is not None and catalog_marker!=last_catalog)
        if catalog_marker is not None:self.studio.observed_catalog_revision=catalog_marker
        had_catalog=bool(self.studio.slots)

        current={k:profile.get(k) for k in ('index','name','edited','auto_haptics_enable')}
        if profile.get('auto_haptics_enable')==1:
            current.update({key:profile[key] for key in ('mix_native_level','ah_dsp_source') if key in profile})
        elif profile.get('auto_haptics_enable')==2 and 'ah_dsp_source' in profile:
            current['ah_dsp_source']=profile['ah_dsp_source']

        current.update({key: profile[key] for key in ('auto_mute_mix', 'auto_mute_replace') if key in profile})
        if result.get('row'):

            self.studio.binding.bind_hid(result['row'])

            profile=dict(profile,device_row=result['row'],device_serial=result['row'].get('serial_number'))

        diagnostic = getattr(self, 'device_diagnostics', None)
        revision = profile.get('config_token')
        route_changed = old != current or self.studio.profile_path != path
        preview = diagnostic.optimizer_result if diagnostic is not None else None
        previous_revision = preview.get('revision') if preview else self.studio.observed_profile_revision
        revision_changed = bool(revision and previous_revision and previous_revision != revision)
        if diagnostic is not None and (route_changed or revision_changed):
            diagnostic.invalidate_optimizer_preview()
        if not route_changed:
            if revision:
                self.studio.observed_profile_revision = revision

        editor=self.studio_settings
        observes_editor=editor.path in (None,previous_path,path)
        editor_revision_changed = bool(not editor.external_stale and revision and editor.path == path and editor.profile_revision
                                       and revision != editor.profile_revision)

        if editor_revision_changed and editor.doc.dirty and not route_changed:
            from studio_slots import checksum_only_change
            if checksum_only_change(editor.profile_revision,revision):
                editor_revision_changed=False

        refresh_editor=observes_editor and (reconnect or editor.path!=path and not editor.external_stale)
        if observes_editor and (editor.loaded or editor.built and refresh_editor):

            stamp={k:profile.get(k) for k in ('index','name','edited')}

            if (refresh_editor or editor_revision_changed or route_changed and (
                    editor.profile_stamp!=stamp or editor.doc.baseline.get('auto_haptics_enable')!=profile.get('auto_haptics_enable')
                    or any(key in current and editor.doc.baseline.get(key)!=current[key]
                           for key in ('mix_native_level','ah_dsp_source','auto_mute_mix','auto_mute_replace')))):

                editor.write_ready=False;editor.external_stale=True
                editor.invalidate_slot_cache()

                if editor.built:

                    mode={0:'Off',1:'Mix',2:'Replace'}.get(profile.get('auto_haptics_enable'),_ui_tr('미확인'))

                    editor.identity.set(_ui_tr('현재 프로필 · ')+str(profile.get('name') or _ui_tr('미저장 설정'))+_ui_tr(' · 오디오햅틱 ')+mode)

                    if reconnect:
                        message=(_ui_tr('재연결 확인 · 편집값을 보관했습니다. 새로 고침으로 확인하세요.')
                                 if editor.doc.dirty else _ui_tr('재연결 확인 · 설정을 다시 읽습니다.'))
                    else:message=_ui_tr('외부 프로필 변경 · 새로 고침이 필요합니다.')
                    editor.progress.configure(text=message)

                editor.update_state()

                macro=getattr(editor,'macro_editor',None)

                if (editor.built and self.selected_tab==2 and not editor.doc.dirty and not editor.busy

                        and not (macro is not None and not macro.closed)):

                    editor.begin_entry()

        if catalog_changed or reconnect:
            self.studio.catalog_invalid=True
            if observes_editor:
                editor.invalidate_slot_cache()
                if editor.built and self.selected_tab==2 and editor.category==5 and not refresh_editor:
                    editor.schedule_entry()

        if route_changed or reconnect:
            self.studio._observe_profile(path,profile);self.studio._sync_current_profile(path,profile)
        if (catalog_changed or reconnect) and self.selected_tab==0 and (had_catalog or previous_path is not None):
            self.studio.discover(allow_running=True,refresh=True,target_device=result.get('row') or {'path':path})
        if not route_changed and not reconnect:return
        if self.engine and self.studio.native_mix_conflict():
            self.stop(message=tr('Mix 네이티브 햅틱 혼합을 쓰려면 햅틱 입력 채널을 앞 채널(Front)로 변경하세요.'),reason='invalid_route')
        elif (self.engine and not self.studio.haptics_blocked
              and getattr(self.engine,'studio_live',False)!=(self.studio.rear_control_required() and self.filter_on.get())):
            self.stop(message=_ui_tr('Studio 출력 경로가 변경되었습니다. 다시 시작하세요.'),reason='invalid_route')

        self.studio.enforce_haptics_policy();self.last_render=None;self.render()



    def _profile_tick(self):
        if self._closing or self._close_requested:return
        now=time.monotonic()
        resumed=now-self._last_hid_tick>=5
        self._last_hid_tick=now
        if self.hid_changes.take() or resumed:
            from windows_device_identity import invalidate_identity_cache
            invalidate_identity_cache()
            self.studio.wake_discovery()
            self.profile_watch.wake_discovery()
        self._watch_external_profile()
        current=product_status.connection(self)
        if current!=getattr(self,'_last_link_state',None):
            event=dict(previous=getattr(self,'_last_link_state',None),current=current,
                       observed_utc=product_status.timestamp())
            self.last_link_event=event
            if current in ('pico','retry','pad') and event['previous'] in ('ready','unknown','audio'):
                self.last_link_loss=event
            elif current=='ready' and getattr(self,'last_link_loss',None):
                self.last_link_recovery=event
            self._last_link_state=current
            self.render()
        waiting=(not self.studio.binding.snapshot().hid_path
                 or self.profile_watch.next_check==float('inf'))
        self.root.after(1000 if waiting else 200,self._profile_tick)

    def _watch_external_profile(self):
        paused=(self._closing or self._close_requested or self._stopping or self.studio_power.blocked
                or self.studio.busy or self.studio_settings.busy)
        watch_audio=self.run_intent.requested and (self.engine is not None or self.run_intent.profile_paused)
        watch_mute=self.studio.binding.snapshot().hid_path is not None
        observation=self.profile_watch.tick(self.studio.binding,
            enabled=self.profile_watch_enabled and (watch_audio or watch_mute),
            token=self.run_intent.generation,seed=self.studio.observed_profile,paused=paused)
        if observation:
            self._mute_macro_policy=(observation['path'],observation['profile'].get('mute_macro',False))
            self._external_profile(observation)
            self._update_mute_state()
        elif (not paused and self.profile_watch.failures>=2 and self.studio_settings.write_ready
              and self.studio_settings.path==self.studio.binding.snapshot().hid_path):
            self.studio_settings.invalidate_profile()
        if self.run_intent.profile_paused and self.run_intent.route!=self._run_route():
            self.run_intent.stop('route_changed')
        if (not paused and self.engine is None and self.run_intent.can_resume(self._run_route())
                and self.studio.auto_haptics_mode in (1,2)):
            self.start(automatic=True)

    def tick(self):
        while True:
            try: item=self._refresh_results.get_nowait()
            except queue.Empty: break
            if self._closing: continue
            if item[0]=="games": self._finish_game_refresh(*item[1:])
            else: self._finish_device_refresh(*item[1:])
        if self.engine:
            self.engine.diagnostics_enabled=self._diagnostics_visible()

        self._update_mute_state()
        update_diagnostics_button(self)

        self.studio_power.tick()

        if self.studio_power.state=='closing':return

        if self.studio_power.blocked and not self._closing:

            self.root.after(1000,self.tick)

            return

        self.controller_presence.tick(self.engine,self.studio.profile_path,

                                      paused=self._closing or self._close_requested or self._stopping or self.studio.busy or self.studio_settings.busy,

                                      serial=self.studio.device_serials.get(self.studio.profile_path),binding=self.studio.binding)

        idle_enabled=(self.engine is None and not self._stopping and self.selected_tab==0

                      and not (self._closing or self._close_requested or self.studio.busy or self.studio_settings.busy)

                      and '--smoke-test' not in sys.argv)

        if self.idle_presence.tick(self.studio.binding,enabled=idle_enabled) is False:

            self.studio.mark_pico_absent()

            self.status.set(_ui_tr('연결된 듀얼센스가 없습니다.'))

            self.studio.current_profile=None;self.studio.current_profile_name=None

            self.studio.observed_profile=None;self.studio.observed_profile_revision=None;self.studio.auto_haptics_mode=None

            self.studio.catalog_invalid=True;self.studio.last_profile_check=-1e9

            editor=self.studio_settings

            editor.write_ready=False;editor.pico_recognized=False;editor.external_stale=True
            editor.invalidate_slot_cache()

            if editor.built:

                editor.identity.set(_ui_tr('연결된 듀얼센스가 없습니다.'));editor.update_state()

            self.battery.generation+=1;self.battery.state='disconnected';self.battery.value=None

            self.run_intent.stop('controller_disconnected');self.last_render=None;self.render()

        # Recover controls if initialization or a running backend exits unexpectedly.

        if self.engine and not self._stopping and not self.engine.thread.is_alive():

            message=tr(self.engine.status)

            if self.controller_presence.disconnected:

                message=_ui_tr('듀얼센스 연결이 해제되어 전송이 중단되었습니다.')

            if self.active_process_pid and self._process_sampler.is_running(self.active_process_pid,self.active_process_started) is False:

                message=(self.active_process_name or _ui_tr('대상 프로세스'))+_ui_tr(' 종료 · 자동 정지')

            if not self.run_intent.profile_paused:self.run_intent.stop('engine_exit')

            if not getattr(self.engine, 'output_is_closed', lambda: True)():
                self.stop(message=self._stop_message or message, reason='engine_exit')
                return
            self._finish_stop(self._stop_message or message)

            if self._closing: return

        if self._closing and self.engine and not self._stopping and time.monotonic()>=self._next_stop_retry:

            self.stop()

        # One selected PID is checked every five seconds; no repeated process-list scan.

        if self.engine and not self._stopping and self.active_process_pid and time.monotonic()>=self.next_process_check:

            self.next_process_check=time.monotonic()+self.process_check_interval

            alive=self._process_sampler.is_running(self.active_process_pid,self.active_process_started)

            if alive is False:

                ended_name=self.active_process_name or _ui_tr('대상 프로세스')

                self.stop(message=ended_name+_ui_tr(' 종료 · 자동 정지'))

        # Check the existing connection state on the UI tick, even minimized.

        # No additional HID enumeration or audio-thread work is required.

        waiting=(self.engine is not None and not self._stopping and

                 (self.controller_presence.disconnected or self.engine.reconnecting or self.engine.phase=='waiting'))

        if waiting:

            now=time.monotonic()

            if self._reconnect_wait_engine is not self.engine or self._reconnect_wait_since is None:

                self._reconnect_wait_engine=self.engine;self._reconnect_wait_since=now

            elif now-self._reconnect_wait_since>=8.:

                initial=not getattr(self.engine,'blocks',0)
                message=_ui_tr('최초 오디오 연결 대기 8초 초과 · 자동 정지') if initial else _ui_tr('재연결 대기 8초 초과 · 자동 정지')
                detail=getattr(self.engine,'output_wait_reason','')
                self.stop(message=message+(' · '+detail if detail else ''),reason='initial_output_timeout' if initial else 'reconnect_timeout')

        else:

            self._reconnect_wait_engine=None;self._reconnect_wait_since=None

        # No animation or live plots; no hidden/minimized statistics work.

        if self.engine and not self._stopping and not self.engine.stop_event.is_set() and self.root.state()!='iconic':

            engine_status=self.engine.status

            if self.active_process_name and engine_status.startswith(_ui_tr('지정 프로세스 PID ')):

                tail=engine_status.split(' · ',1)

                engine_status=_ui_tr('지정 프로세스 · ')+self.active_process_name+(' · '+tail[1] if len(tail)>1 else '')

            engine_status=tr(engine_status)

            if self.controller_presence.disconnected:

                engine_status=_ui_tr('듀얼센스 연결 해제 · 재연결 대기 중')

            if self.status.get()!=engine_status:self.status.set(engine_status)

            if self._engine_display_state() != self._last_engine_display:
                self.render()

        self._update_diagnostics()

        preferred=self.studio.profile_path

        self.battery.tick(paused=self._closing or self.studio.busy or self.studio_settings.busy
                          or self.idle_presence.absent or self.studio.pico_available is not True
                          or self.profile_watch.failures>=2 or '--smoke-test' in sys.argv,preferred=preferred)

        if '--smoke-test' not in sys.argv:self.studio.recover_battery_connection(self.battery)

        self.brand_wordmark.show_status(self.battery.state,self.battery.value)

        self.root.after(1000,self.tick)





def smoke(app,report):

    from types import SimpleNamespace

    app.scope.set('process'); app.channel.set(next(k for k,v in CHANNELS.items() if v==6))
    app.center.set(False); app.rear.set(False); app.lfe.set(False)
    app.filter_on.set(True); app.strength.set(73); app.limiter.set(_ui_tr('부드러운 제한'))
    app.update_controls()
    results={'manual_surround_mixed':(app.controls.center,app.controls.rear,app.controls.lfe,
                                      app.controls.limiter)==(True,True,True,'hard')}
    app.filter_switch.invoke()
    results['filter_off_maps_to_bypass']=app.controls.bypass and all(not w.enabled for w in app.filter_widgets)
    app.filter_switch.invoke()
    results['filter_on_maps_to_processing']=not app.controls.bypass
    results['release_title'] = app.root.title() == f'DS5Light v{APP_VERSION} - Studio'
    if BUILD_ID != 'source':
        results['diagnostic_build_id'] = app.app_build_label.cget('text').endswith(BUILD_ID)

    if '--preset-test-path' in sys.argv:

        app.slot_name.set(_ui_tr('UI 시험')); app.desired_game='test_game.exe'; app.save_slot()
        deadline=time.monotonic()+5
        while app.file_save_busy and time.monotonic()<deadline:
            app.root.update();time.sleep(.01)

        app.filter_on.set(False); app.strength.set(12); app.center.set(False); app.rear.set(False); app.lfe.set(False); app.limiter.set(_ui_tr('부드러운 제한')); app.update_controls(); app.load_slot()

        results['preset_roundtrip']=app.filter_on.get() and app.strength.get()==73 and app.controls.rear and app.controls.lfe and app.controls.center and app.controls.limiter=='hard' and app.desired_game=='test_game.exe'

    app.root.update_idletasks()

    clipped=[]

    def bounds(widget):

        for child in widget.winfo_children():

            if child.winfo_viewable() and not isinstance(child,tk.Toplevel):

                x=child.winfo_rootx()-app.root.winfo_rootx(); y=child.winfo_rooty()-app.root.winfo_rooty()

                if x<0 or y<0 or x+child.winfo_width()>app.root.winfo_width()+1 or y+child.winfo_height()>app.root.winfo_height()+1:

                    clipped.append(str(child))

                bounds(child)

    bounds(app.root)

    results['widgets_outside_window']=clipped

    app.open_connection(); app.root.update_idletasks()

    app.scope.set('process'); app.render()

    results['process_connection_fields']=str(app.conn_widgets['source']['state'])=='disabled' and str(app.conn_widgets['channel']['state'])=='readonly'

    app.scope.set('device'); app.render()

    results['device_connection_fields']=str(app.conn_widgets['source']['state'])=='readonly' and str(app.conn_widgets['channel']['state'])=='readonly'

    results['page_focus_border_fixed']=app.pages.cget('highlightcolor')==BORDER

    results['process_icons_visible']='tree' in str(app.process_table['show'])

    results['caption_uses_program_icon']=(Path(__file__).parent/'assets/dslight.ico').is_file() and not hasattr(app,'caption_icon')

    results['redundant_mode_removed']=not hasattr(app,'normal_button') and app.mode.get()=='normal'

    import hid

    results['studio_hid_backend_loaded']=callable(hid.enumerate)

    results['studio_starts_without_hid_polling']=app.studio.poll_id is None and not app.studio.busy

    app.select_tab(0);app.root.update_idletasks()
    results['main_channel_and_filter']=bool(app.channel_choice.winfo_viewable() and app.filter_switch.winfo_viewable())

    results['impact_control_present']=app.impact_slider.maximum==100

    results['auto_channel_available']=0 in CHANNELS.values() and 8 in CHANNELS.values()
    results['studio_live_automatic'] = not app.studio.rear_control_required()


    from device_diagnostics_ui import DeviceDiagnosticsDialog
    diagnostic = DeviceDiagnosticsDialog(app)
    app.device_diagnostics = diagnostic
    try:
        app.root.update_idletasks()
        results['studio_exclusive_replay_button_present'] = bool(diagnostic.exclusive_button.winfo_exists())
        results['dsp_optimizer_preview_present'] = bool(diagnostic.preview_button.winfo_exists())
        results['dsp_wav_signal_compare_present'] = bool(diagnostic.signal_button.winfo_exists())
        results['dsp_optimizer_apply_disabled_on_open'] = (
            bool(diagnostic.route_button.winfo_exists())
            and str(diagnostic.route_button.cget('state')) == 'disabled')
        results['dsp_pc_gain_apply_disabled_on_open'] = (
            bool(diagnostic.pc_gain_button.winfo_exists())
            and str(diagnostic.pc_gain_button.cget('state')) == 'disabled')
        results['studio_intensity_apply_disabled_on_open'] = (
            str(diagnostic.intensity_button.cget('state')) == 'disabled')
        results['studio_exclusive_replay_idle_on_open'] = (
            not diagnostic.busy and str(diagnostic.exclusive_button.cget('state')) == 'disabled')
    finally:
        diagnostic.close()


    editor=app.studio_settings

    editor.build();editor.loaded=True

    app.select_tab(2);app.root.update_idletasks()

    results['studio_settings_native_tab']=editor.built and app.selected_tab==2

    results['studio_settings_right_aligned']=app.tabs._left(2)+app.tabs.tab_width==app.tabs.winfo_width()

    from studio_fields import FIELDS

    results['studio_stable_field_count']=len(FIELDS)

    for category in range(6):editor.select_category(category);app.root.update_idletasks()

    results['studio_settings_categories_render']=True

    editor.loaded=False

    app.studio.close(); app.select_tab(0)

    results.update(language=LANGUAGE,controls=asdict(app.controls),tk_window_created=True,audio_started=False,width=app.root.winfo_width(),height=app.root.winfo_height(),requested_height=app.root.winfo_reqheight(),inputs=app.inputs,outputs=app.outputs,preset_slots=SLOT_COUNT)

    report.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')

    return results





def make_close_handler(app,lock):
    root=app.root
    deadline=None;retry=None;prompting=False

    def recheck():
        nonlocal retry
        retry=None
        close()

    def close():
        nonlocal deadline,retry,prompting
        if app._closing or retry is not None or prompting:return
        if deadline is None:
            editor=app.studio_settings
            doc=getattr(editor,'doc',None)
            if doc is not None and (doc.dirty or doc.macros_pending_flash or getattr(editor,'invalid',None)
                                    or getattr(editor,'failed_draft',None)):
                prompting=True
                try:
                    if not messagebox.askyesno(ui_text('미저장 편집 내용','Unsaved edits'),
                        ui_text('저장하지 않은 Studio 편집 내용이 있습니다. 변경 내용을 버리고 종료할까요?',
                                'There are unsaved Studio edits. Discard them and exit?'),parent=root):
                        return
                finally:prompting=False
            app._close_requested=True
            app.studio._cancel.set()
            deadline=time.monotonic()+8
        editor=app.studio_settings
        diagnostic=getattr(app,'device_diagnostics',None)
        if diagnostic is not None and not diagnostic.closing:diagnostic.close()
        diagnostic=getattr(app,'device_diagnostics',None)
        if diagnostic is None and editor.recording and not editor.busy and not app.studio.busy:
            editor.finish_recording_for_close()
        if editor.busy and not editor.closing_recording:editor.cancel.set()
        waiting=diagnostic is not None or editor.busy or app.studio.busy or editor.recording
        force=False
        if waiting:
            app.status.set(_ui_tr('장치 작업을 종료하는 중…'))
            if time.monotonic()>=deadline:
                prompting=True
                try:force=confirm_hid_shutdown(diagnostic.window if diagnostic is not None else root)
                finally:prompting=False
                deadline=time.monotonic()+8
            if not force:
                retry=root.after(100,recheck)
                return

        app._closing=True
        if force:
            diagnostic=getattr(app,'device_diagnostics',None)
            if diagnostic is not None:diagnostic.close(force=True)
        app.battery.close()
        app.controller_presence.close();app.idle_presence.close();app.profile_watch.close()
        app.hid_changes.close()
        app.mute_shortcut.close()
        app.studio.close()
        editor.close()
        pending={'preferences','audio'}
        if getattr(app,'file_save_busy',False):pending.add('file')
        def finish(component):
            if component not in pending:return
            pending.remove(component)
            if pending:return
            # A daemon may still be in the HID driver. Windows retains the mutex until process exit.
            if not force:lock.close()
            root.destroy()
        if 'file' in pending:app._after_file_save=lambda:finish('file')
        app.stop(on_complete=lambda:finish('audio'))
        app.flush_preferences(on_complete=lambda:finish('preferences'))

    return close


def mark_main_window(root):
    if sys.platform!='win32':return
    import ctypes as c
    user=c.windll.user32
    user.GetAncestor.restype=c.c_void_p
    hwnd=user.GetAncestor(c.c_void_p(root.winfo_id()),2)
    if hwnd:user.SetPropW(c.c_void_p(hwnd),'DS5Light.MainWindow.v1',1)


def activate_main_window():
    if sys.platform!='win32':return False
    import ctypes as c
    user=c.windll.user32
    found=[]
    @c.WINFUNCTYPE(c.c_int,c.c_void_p,c.c_ssize_t)
    def visit(handle,_):
        hwnd=c.c_void_p(handle)
        if user.GetPropW(hwnd,'DS5Light.MainWindow.v1')!=1:return 1
        if not user.IsHungAppWindow(hwnd):
            if user.IsIconic(hwnd) or not user.IsWindowVisible(hwnd):user.ShowWindowAsync(hwnd,9)
            user.GetLastActivePopup.restype=c.c_void_p
            found.append(bool(user.SetForegroundWindow(c.c_void_p(user.GetLastActivePopup(hwnd) or handle))))
        return 0
    user.EnumWindows(visit,0)
    return any(found)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == '--studio-exclusive-replay':
        from studio_replay import packaged_exclusive_main

        raise SystemExit(packaged_exclusive_main(sys.argv[2:]))


    enable_dpi_awareness()
    root=tk.Tk(); lock=None

    try:

        isolated_smoke='--smoke-test' in sys.argv and all(flag in sys.argv for flag in ('--preferences-test-path','--preset-test-path','--ui-test-path'))

        lock=InstanceLock('Local\\DS5LightSmoke-'+str(os.getpid())) if isolated_smoke else InstanceLock()

        app=App(root)
        if not isolated_smoke:mark_main_window(root)

    except AlreadyRunning:
        root.withdraw()
        if not activate_main_window():
            messagebox.showinfo('DS5Light',ui_text('DS5Light가 이미 실행 중입니다. 작업 표시줄을 확인하세요.',
                'DS5Light is already running. Check the taskbar.'),parent=root)
        root.destroy()
        return
    except Exception as exc:

        if '--smoke-test' in sys.argv:

            Path(sys.argv[sys.argv.index('--smoke-test')+1]).write_text(json.dumps({'error':str(exc)},ensure_ascii=False),encoding='utf-8')

        else:
            root.withdraw()
            messagebox.showerror(_ui_tr('실행 실패'),tr(str(exc)),parent=root)

        if lock: lock.close()

        root.destroy(); return

    close=make_close_handler(app,lock)
    app.request_close=close

    root.protocol('WM_DELETE_WINDOW',close)

    if '--smoke-test' in sys.argv:

        report=Path(sys.argv[sys.argv.index('--smoke-test')+1])

        def run_smoke():

            try: smoke(app,report)

            except Exception as exc: report.write_text(json.dumps({'error':str(exc)},ensure_ascii=False),encoding='utf-8')

            finally: close()

        root.after(2000,run_smoke)

    if '--silent-probe-report' in sys.argv:

        report=Path(sys.argv[sys.argv.index('--silent-probe-report')+1])

        def begin_probe():

            try:

                app.engine=Engine(controls=Controls(bypass=True),silent=True); app.engine.start()

                root.after(8000,end_probe)

            except Exception as exc:

                report.write_text(json.dumps({'error':str(exc)},ensure_ascii=False),encoding='utf-8'); close()

        def end_probe():

            if app.engine:

                app.engine.stop(); report.write_text(json.dumps(app.engine.stats(),ensure_ascii=False,indent=2),encoding='utf-8')

            close()

        root.after(100,begin_probe)

    if '--process-probe-report' in sys.argv:

        report=Path(sys.argv[sys.argv.index('--process-probe-report')+1])

        def process_probe():

            import time

            from process_audio import ProcessCaptureStream

            stream=None

            try:

                stream=ProcessCaptureStream(os.getpid(),6); until=time.perf_counter()+2; frames=0

                while time.perf_counter()<until:

                    if stream.get_read_available()>=480: stream.read(480); frames+=480

                    else: time.sleep(.001)

                result=dict(process_api_opened=True,frames=frames,channels=6,drops=stream.drops,stale=stream.stale,dongle_output=False,audio_recorded=False)

            except Exception as exc: result=dict(error=str(exc))

            finally:

                if stream: stream.close()

            report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8'); close()

        root.after(100,process_probe)

    root.mainloop()



if __name__=='__main__': main()

