# -*- coding: utf-8 -*-
"""Accesibilidad de desplazamiento de interfaz exclusivamente (sin trading).

Windows precision touchpads issue Tk's <MouseWheel> event.  Attach a dedicated
bindtag *before* Tk class bindings to prevent accidental combobox/scale value
changes and double scrolling.  Dispatch to the deepest scrollable region under
pointer, including when the pointer rests on labels, entries or other children.
Does not intercept mouse gestures on a non-scrollable chart.
"""
from __future__ import annotations
import tkinter as tk
from tkinter import ttk

class TouchpadScroll:
    def __init__(self, root):
        self.root = root
        self.tag = 'ArcanaQuantWheelV120_' + str(root).replace('.', '_').replace('!', '_')
        self.fractions = {}
        self.job = None
        root.bind('<Destroy>', self._on_destroy, add='+')
        root.bind_class(self.tag, '<MouseWheel>', self._wheel)
        root.bind_class(self.tag, '<Shift-MouseWheel>', self._wheel)
        root.bind_class(self.tag, '<Button-4>', self._wheel)
        root.bind_class(self.tag, '<Button-5>', self._wheel)
        # Existing UI is static; the light periodic pass also covers any
        # widgets created later (e.g. changes to notebooks, detail panels).
        self._install_tree()

    def _on_destroy(self,event):
        if event.widget is not self.root:return
        if self.job is not None:
            try:self.root.after_cancel(self.job)
            except tk.TclError:pass
            self.job=None

    def _install_tree(self):
        try:
            if not self.root.winfo_exists():
                self.job = None
                return
            nodes=[self.root]
            while nodes:
                widget=nodes.pop()
                tags=widget.bindtags()
                if self.tag not in tags:
                    # Put before the default widget class handlers to avoid
                    # native Treeview/Text scrolling on top of ours.
                    widget.bindtags((tags[0],self.tag)+tags[1:])
                nodes.extend(widget.winfo_children())
            self.job=self.root.after(2300,self._install_tree)
        except tk.TclError:
            self.job = None

    @staticmethod
    def _has_scroll_region(widget,axis='y'):
        try:
            if isinstance(widget,tk.Canvas):
                raw=str(widget.cget('scrollregion')).strip()
                if not raw:return False  # Chart canvas: no scrolling.
                bounds=[float(i) for i in raw.split()]
                if len(bounds)!=4:return False
                return (bounds[3]-bounds[1]>widget.winfo_height()+2) if axis=='y' else (bounds[2]-bounds[0]>widget.winfo_width()+2)
            if isinstance(widget,(tk.Text,tk.Listbox,ttk.Treeview)):
                start,end=widget.yview() if axis=='y' else widget.xview()
                return end-start < 0.9999
        except (tk.TclError,ValueError,TypeError):
            pass
        return False

    def _find_target(self,widget,axis):
        # Prefer an inner Text/Treeview over the outer canvas, but use the
        # canvas when the cursor hovers over its passive labels/entries.
        while widget is not None:
            if self._has_scroll_region(widget,axis):return widget
            if widget is self.root:break
            try:widget=widget.master
            except (AttributeError,tk.TclError):break
        return None

    def _wheel(self,event):
        try:
            axis='x' if event.state & 0x0001 else 'y'
            # Tk's event.widget is the most precise target for Windows two-finger
            # gestures.  Fall back to the physical pointer for synthetic/forwarded
            # events only when needed.
            target=self._find_target(event.widget,axis)
            if target is None:
                pointed=self.root.winfo_containing(self.root.winfo_pointerx(),self.root.winfo_pointery())
                target=self._find_target(pointed,axis)
            if target is None:
                # Protect combo/scale from wheel-induced parameter changes.
                if isinstance(event.widget,(ttk.Combobox,tk.Scale,ttk.Scale)):
                    return 'break'
                return None
            if getattr(event,'num',None) in (4,5):
                direction=-1 if event.num==4 else 1
                units=1
            else:
                delta=int(getattr(event,'delta',0) or 0)
                if not delta:return 'break'
                # Precision touchpad deltas may be <120; accumulate them.
                key=(str(target),axis)
                carry=self.fractions.get(key,0.) - delta/120.0
                units=int(carry)
                self.fractions[key]=carry-units
                if units==0:return 'break'
                direction=-1 if units<0 else 1
                units=min(abs(units),8)
            if axis=='x':target.xview_scroll(direction*units,'units')
            else:target.yview_scroll(direction*units,'units')
            return 'break'
        except (tk.TclError,ValueError,TypeError):
            return None


def install_touchpad_scroll(root):
    """Call once for each Tk/Toplevel that has independent scrollable areas."""
    controller=getattr(root,'_aq_touchpad_scroll',None)
    if controller is None:
        controller=TouchpadScroll(root)
        root._aq_touchpad_scroll=controller
    return controller
