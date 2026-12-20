# -*- coding: utf-8 -*-
"""Pruebas offline para ampliar/restaurar el Laboratorio sin alterar el escáner."""
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from coin_research import ResearchWindow

class WindowMaximizeTests(unittest.TestCase):
    def setUp(self):
        self.root=tk.Tk()
        self.root.geometry('1000x700')
        self.app=SimpleNamespace(root=self.root,research_popups={},rows={})
        self.win=ResearchWindow(self.app,'ERAUSDT','5m',lambda path,params:[])
        self.app.research_popups['ERAUSDT']=self.win
        until=time.time()+0.45
        while time.time()<until:
            self.root.update()
            time.sleep(.025)

    def tearDown(self):
        self.win.close()
        self.root.destroy()

    def test_maximize_and_restore_button(self):
        self.assertEqual(self.win.root.wm_transient(),'')
        self.assertTrue(self.win._maximized)
        self.assertIn('RESTAURAR',self.win.window_mode_label.get())
        self.win.toggle_maximize()
        self.root.update()
        self.assertFalse(self.win._maximized)
        self.assertIn('MAXIMIZAR',self.win.window_mode_label.get())
        self.win.toggle_maximize()
        self.root.update()
        self.assertTrue(self.win._maximized)
        self.assertTrue(self.win.canvas.winfo_exists())

    def test_shortcuts_and_existing_layers(self):
        self.win._toggle_maximize_event()
        self.assertFalse(self.win._maximized)
        self.win._toggle_maximize_event()
        self.assertTrue(self.win._maximized)
        self.win._restore_if_maximized()
        self.assertFalse(self.win._maximized)
        self.assertIn('channel',self.win.overlay_layers)
        self.assertIn('flow',self.win.overlay_layers)
        self.assertTrue(self.win.tech_text.winfo_exists())

if __name__=='__main__':unittest.main(verbosity=2)
