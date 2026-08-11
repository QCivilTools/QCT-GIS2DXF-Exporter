# -*- coding: utf-8 -*-
#
# QCT GIS2DXF Exporter -- part of the QCivilTools (QCT) suite
# Copyright (C) 2026 Dat Vu <datmast@gmail.com>
#
# This program is free software; you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the Free
# Software Foundation; either version 2 of the License, or (at your option)
# any later version. See the LICENSE file for details.
#
"""
QCT GIS2DXF Exporter -- qct_menu

Shared registration helpers for the QCivilTools (QCT) suite.

Every QCT plugin hangs off one top-level "QCivilTools" menu in the QGIS menu
bar and one shared "QCivilTools" toolbar, rather than burying itself under
Plugins -> ... . Whichever QCT plugin loads first creates them; the rest find
and reuse them. The last one to unload takes them away again.

Discovery is deliberately forgiving: the menu is matched first on object name,
then on visible title, so a QCT plugin built before this helper existed is
still recognised instead of a second duplicate menu appearing.

Drop this module into any other QCT plugin unchanged.

Author: Dat Vu
"""

from qgis.PyQt.QtWidgets import QMenu, QToolBar

QCT_TITLE = "QCivilTools"
QCT_MENU_OBJECT = "QCivilToolsMenu"
QCT_TOOLBAR_OBJECT = "QCivilToolsToolBar"

# QGIS gives its own menus these object names; we slot in ahead of Help.
_HELP_MENU_OBJECTS = ("mHelpMenu", "HelpMenu")


def _clean(title):
    return (title or "").replace("&", "").strip()


def find_qct_menu(iface):
    """Return the existing QCivilTools menu, or None."""
    mw = iface.mainWindow()
    menu = mw.findChild(QMenu, QCT_MENU_OBJECT)
    if menu is not None:
        return menu
    for action in mw.menuBar().actions():
        sub = action.menu()
        if sub is not None and _clean(sub.title()) == QCT_TITLE:
            return sub
    return None


def qct_menu(iface):
    """Return the QCivilTools menu, creating it if this is the first QCT plugin."""
    menu = find_qct_menu(iface)
    if menu is not None:
        return menu

    menubar = iface.mainWindow().menuBar()
    menu = QMenu(QCT_TITLE, menubar)
    menu.setObjectName(QCT_MENU_OBJECT)

    before = None
    for action in menubar.actions():
        sub = action.menu()
        if sub is not None and (sub.objectName() in _HELP_MENU_OBJECTS
                                or _clean(sub.title()) == "Help"):
            before = action
            break
    if before is not None:
        menubar.insertMenu(before, menu)
    else:
        menubar.addMenu(menu)
    return menu


def add_to_qct_menu(iface, action):
    """Insert an action into the QCivilTools menu, keeping it alphabetical."""
    menu = qct_menu(iface)
    label = _clean(action.text()).lower()
    for existing in menu.actions():
        if _clean(existing.text()).lower() > label:
            menu.insertAction(existing, action)
            return menu
    menu.addAction(action)
    return menu


def remove_from_qct_menu(iface, action):
    """Remove an action; tear the menu down once the last QCT plugin unloads."""
    menu = find_qct_menu(iface)
    if menu is None:
        return
    menu.removeAction(action)
    if not menu.actions():
        menubar = iface.mainWindow().menuBar()
        menubar.removeAction(menu.menuAction())
        # deleteLater() alone is not enough: until the event loop runs the
        # orphan is still a child of the main window and findChild() would
        # hand it back, so a plugin reload would attach itself to a detached,
        # invisible menu. Clear the identity and the parent immediately.
        menu.setObjectName("")
        menu.setParent(None)
        menu.deleteLater()


def qct_toolbar(iface):
    """Return the shared QCivilTools toolbar, creating it on first use."""
    mw = iface.mainWindow()
    toolbar = mw.findChild(QToolBar, QCT_TOOLBAR_OBJECT)
    if toolbar is not None:
        return toolbar
    for bar in mw.findChildren(QToolBar):
        if _clean(bar.windowTitle()) == QCT_TITLE:
            return bar
    toolbar = iface.addToolBar(QCT_TITLE)
    toolbar.setObjectName(QCT_TOOLBAR_OBJECT)
    return toolbar


def add_to_qct_toolbar(iface, action):
    toolbar = qct_toolbar(iface)
    toolbar.addAction(action)
    return toolbar


def remove_from_qct_toolbar(iface, action):
    mw = iface.mainWindow()
    toolbar = mw.findChild(QToolBar, QCT_TOOLBAR_OBJECT)
    if toolbar is None:
        return
    toolbar.removeAction(action)
    if not toolbar.actions():
        mw.removeToolBar(toolbar)
        toolbar.setObjectName("")
        toolbar.setWindowTitle("")
        toolbar.setParent(None)
        toolbar.deleteLater()
