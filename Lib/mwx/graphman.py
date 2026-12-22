#! python3
"""Graph manager.
"""
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from importlib import import_module, reload
from bdb import BdbQuit
import threading
import traceback
import builtins
import inspect
import sys
import os
import platform
import json
import wx
from wx import aui
from wx import stc

import numpy as np
from numpy import nan, inf  # noqa # necessary to eval

from matplotlib import cm
from matplotlib import colors
from matplotlib import pyplot as plt
from PIL import Image
from PIL.TiffImagePlugin import TiffImageFile

from . import framework as mwx
from .utilus import funcall as _F
from .utilus import ignore, warn, fix_fnchars
from .controls import KnobCtrlPanel, Icon
from .framework import CtrlInterface, AuiNotebook, Menu, FSM
from .matplot2g import GraphPlot
from .matplot2lg import Histogram


def imshow(src):
    plt.imshow(src, cmap=cm.gray)
    plt.grid(False)
    plt.show()


def plot(*args, **kwargs):
    plt.plot(*args, **kwargs)
    plt.grid(True)
    plt.show()


def mplot(*args, **kwargs):
    for x in args:
        plt.plot(x, **kwargs)
    plt.grid(True)
    plt.show()


def scatter(x, y, *args, **kwargs):
    plt.scatter(x, y, *args, **kwargs)
    plt.grid(True)
    plt.show()


def clear():
    """clear figure (and the stack of memory)."""
    plt.close()
    plt.clf()


class Thread:
    """Thread manager for graphman.Layer
    
    The worker:thread runs the given target.
    
    Attributes:
        target: A target method of the Layer.
        result: A variable that retains the last retval of f.
        worker: Reference of the worker thread.
        owner: Reference of the handler owner (was typ. f.__self__).
               If None, the thread_event is handled by its own handler.
        event: A common event flag to interrupt the process.
    
    There are two flags to check the thread status:
    
     - active: A flag of being kept going.
               Check this to see the worker is running and intended being kept going.
     - running: A flag of being running now.
                Watch this to verify the worker is alive after it has been inactivated.
    
    The event object can be used to suspend/resume the thread:
    
        1. event.clear -> clear flag so that the thread suspends when wait is called.
        2. event.wait -> wait until the chequer flag to be set True.
        3. event.set -> set flag to resume the thread.
        
        The event.wait blocks until the internal flag is True when it is False,
        and returns immediately when it is True.
    """
    @property
    def running(self):
        if self.worker:
            return self.worker.is_alive()
        return False

    def __init__(self, owner=None):
        self.owner = owner
        self.worker = None
        self.target = None
        self.result = None
        self.active = 0
        self.event = threading.Event()
        self.event.set()
        try:
            self.handler = self.owner.handler
        except AttributeError:
            self.handler = FSM({  # DNA<Thread>
                None : {
                 'thread_begin' : [None],
                   'thread_end' : [None],
                },
            })

    def __del__(self):
        if self.active:
            self.Stop()

    @contextmanager
    def entry(self):
        """Exclusive reentrant lock manager.
        Allows only this worker (but no other thread) to enter.
        """
        frame = inspect.currentframe().f_back.f_back
        name = frame.f_code.co_name
        
        ## Other threads are not allowed to enter.
        ct = threading.current_thread()
        assert self.worker is ct, f"{ct.name} are not allowed to enter {name!r}."
        
        ## The thread must be activated to enter.
        ## assert self.active, f"{self!r} must be activated to enter {name!r}."
        yield self

    def _binds(self, event, action):
        ## Append a one-time transaction to the context.
        @wraps(action)
        def _act(*v, **kw):
            try:
                return action(*v, **kw)
            finally:
                self.handler.unbind(event, _act)
        return self.handler.bind(event, _act)

    def enters(self, f, /, *args, **kwargs):
        """Decorator to add a one-time handler for the enter event.
        The specified function will be called from the main thread.
        """
        return self._binds('thread_begin', _F(f, *args, **kwargs))

    def exits(self, f, /, *args, **kwargs):
        """Decorator to add a one-time handler for the exit event.
        The specified function will be called from the main thread.
        """
        return self._binds('thread_end', _F(f, *args, **kwargs))

    def wraps(self, f, *args, **kwargs):
        """Decorator for a function that starts a new thread."""
        @wraps(f)
        def _f(*v, **kw):
            return self.Start(f, *v, *args, **kw, **kwargs)
        return _f

    def check(self, timeout=None):
        """Check the thread event flags."""
        if not self.running:
            return None
        if not self.event.wait(timeout):  # wait until set in time
            raise KeyboardInterrupt("timeout")
        if not self.active:
            raise KeyboardInterrupt("terminated by user")
        return True

    def pause(self, msg=None, caption=None):
        """Pause the thread.
        Confirm whether to terminate the thread.
        
        Returns:
            True:  [OK] if terminating.
            False: [CANCEL] otherwise.
        
        Note:
            Use ``check`` method where you want to pause.
            Even after the message dialog is displayed, the thread
            does not suspend until check (or event.wait) is called.
        """
        if not self.running:
            return None
        if not msg:
            msg = ("The thread is running.\n\n"
                   "Do you want to terminate the thread?")
        try:
            self.event.clear()  # suspend
            if wx.MessageBox(   # Confirm closing the thread.
                    msg, caption or wx.MessageBoxCaptionStr,
                    style=wx.OK | wx.CANCEL | wx.ICON_WARNING) == wx.OK:
                self.Stop()
                return True
            return False
        finally:
            self.event.set()  # resume

    def wait(self, timeout, sentinel=None):
        """Halt the thread and wait for the sentinel."""
        if not self.running:
            # warn(f"{sentinel!r} should be awaited from within an active thread.")
            return None
        if sentinel:
            _hook = _F(self.event.set)
            self.handler.bind(sentinel, _hook)
        try:
            self.event.clear()
            return self.event.wait(timeout)  # Wait the sentinel.
        finally:
            self.event.set()
            if sentinel:
                self.handler.unbind(sentinel, _hook)

    def Start(self, f, *args, **kwargs):
        """Start the thread to run the specified function.
        """
        @wraps(f)
        def _f(*v, **kw):
            try:
                wx.CallAfter(self.handler, 'thread_begin', self)
                self.result = f(*v, **kw)
            except BdbQuit:
                pass
            except KeyboardInterrupt as e:
                print("- Thread terminated by user;", e)
            except Exception as e:
                print("- Thread failed in error;", e)
                traceback.print_exc()
                tbstr = traceback.format_tb(e.__traceback__)
                wx.CallAfter(wx.MessageBox,
                             f"{e}\n\n" + tbstr[-1] + f"{type(e).__name__}: {e}",
                             f"Error in the thread running {f.__name__!r}\n\n",
                             style=wx.ICON_ERROR)
            finally:
                self.active = 0
                wx.CallAfter(self.handler, 'thread_end', self)
        
        if self.running:
            wx.MessageBox("The thread is running (Press [C-g] to quit).",
                          style=wx.ICON_WARNING)
            return
        
        self.target = f
        self.result = None
        self.active = 1
        self.worker = threading.Thread(target=_f,
                                args=args, kwargs=kwargs, daemon=True)
        self.worker.start()
        self.event.set()

    def Stop(self):
        """Stop the thread.
        
        Note:
            Use ``check`` method where you want to stop.
            Even after the message dialog is displayed, the thread
            does not suspend until check (or event.wait) is called.
        """
        def _stop():
            with wx.BusyInfo("One moment please, waiting for threads to die..."):
                self.worker.join(1)
        if self.running:
            self.active = 0
            wx.CallAfter(_stop)  # main thread で終了させる


class LayerInterface(CtrlInterface):
    """Graphman.Layer interface mixin.
    
    The layer properties can be configured using the following class variables::
    
        menukey:  menu item key:str in parent menubar
        category: title of notebook holder, otherwise None for single pane
        caption:  flag to set the pane caption to be visible
                  a string can also be specified (default is __module__)
        dockable: flag to set the pane to be dockable or dock_direction
                  type: bool or int (1:top, 2:right, 3:bottom, 4:left, 5:center)
        reloadable: flag to set the Layer to be reloadable
        unloadable: flag to set the Layer to be unloadable
    
    Note:
        parent <Frame> is not always equal to Parent when floating.
        Parent type can be <Frame>, <AuiFloatingFrame>, or <AuiNotebook>.
    """
    MENU = "Plugins"  # default menu for Plugins
    menukey = "Plugins/"
    caption = True
    category = None
    dockable = True
    reloadable = True
    unloadable = True

    graph = property(lambda self: self.parent.graph)
    output = property(lambda self: self.parent.output)
    histogram = property(lambda self: self.parent.histogram)
    selected_view = property(lambda self: self.parent.selected_view)

    message = property(lambda self: self.parent.message)

    ## thread_type = Thread
    thread = None

    ## layout helper function (internal use only)
    pack = mwx.pack

    ## funcall = interactive_call (internal use only)
    funcall = staticmethod(_F)

    ## for debug (internal use only)
    pane = property(lambda self: self.parent.get_pane(self))

    @property
    def Arts(self):
        """List of artists <matplotlib.artist.Artist>."""
        return self.__arts

    @Arts.setter
    def Arts(self, arts):
        for art in (set(self.__arts) - set(arts)):
            art.remove()
        self.__arts = list(arts)
        try:
            ## @TODO: Multiple views are not assumed here.
            view = self.__arts[0].figure.canvas.Parent
            view.extra_artists[self.Name] = self.__arts
        except Exception:
            pass

    @Arts.deleter
    def Arts(self):
        for art in self.__arts:
            art.remove()
        try:
            ## @TODO: Multiple views are not assumed here.
            view = self.__arts[0].figure.canvas.Parent
            view.extra_artists[self.Name] = []
        except Exception:
            pass
        self.__arts = []

    def attach_artists(self, axes, *artists):
        """Attach artists (e.g., patches) to the target axes."""
        for art in artists:
            if art.axes:
                art.remove()
                art._transformSet = False
            axes.add_artist(art)
        self.Arts += [art for art in artists if art not in self.Arts]

    def __init__(self, parent, session=None):
        if hasattr(self, 'handler'):
            warn(f"Duplicate iniheritance of CtrlInterface by {self}.")
        else:
            CtrlInterface.__init__(self)
        
        self.parent = parent
        self.__arts = []
        
        try:
            ## Check if parameters exists without triggering dynamic lookup.
            inspect.getattr_static(self, "parameters")
        except AttributeError:
            self.parameters = None
        
        def copy_params(evt, checked_only=False):
            if isinstance(evt.EventObject, (wx.TextEntry, stc.StyledTextCtrl)):
                evt.Skip()
            elif self.parameters:
                self.copy_to_clipboard(checked_only)
        
        def paste_params(evt, checked_only=False):
            if isinstance(evt.EventObject, (wx.TextEntry, stc.StyledTextCtrl)):
                evt.Skip()
            elif self.parameters:
                self.paste_from_clipboard(checked_only)
        
        def reset_params(evt, checked_only=False):
            self.Draw()
            if self.parameters:
                self.reset_params(checked_only)
        
        self.handler.append({  # DNA<Layer>
            None : {
                   'page_shown' : [None, _F(self.Draw, show=True)],
                  'page_closed' : [None, _F(self.Draw, show=False)],
                  'page_hidden' : [None, _F(self.Draw, show=False)],
                  'pane_docked' : [None, ],
                'pane_undocked' : [None, ],
                 'resize_start' : [None, ],
                   'resize_end' : [None, ],
            },
            0 : {
                  'C-c pressed' : (0, _F(copy_params)),
                'C-S-c pressed' : (0, _F(copy_params, checked_only=1)),
                  'C-v pressed' : (0, _F(paste_params)),
                'C-S-v pressed' : (0, _F(paste_params, checked_only=1)),
                  'C-n pressed' : (0, _F(reset_params)),
                'C-S-n pressed' : (0, _F(reset_params, checked_only=1)),
            },
        })
        self.menu = [
            (wx.ID_COPY, "&Copy params\tCtrl-c", "Copy params",
                lambda v: copy_params(v, checked_only=wx.GetKeyState(wx.WXK_SHIFT)),
                lambda v: v.Enable(bool(self.parameters))),
            
            (wx.ID_PASTE, "&Paste params\tCtrl-v", "Read params",
                lambda v: paste_params(v, checked_only=wx.GetKeyState(wx.WXK_SHIFT)),
                lambda v: v.Enable(bool(self.parameters))),
            (),
            (wx.ID_RESET, "&Reset params\tCtrl-n", "Reset params", Icon('-'),
                lambda v: reset_params(v, checked_only=wx.GetKeyState(wx.WXK_SHIFT)),
                lambda v: v.Enable(bool(self.parameters))),
            (),
            (mwx.ID_(110), "&Reload module", "Reload", Icon('load'),
                lambda v: self.parent.reload_plug(self),
                lambda v: v.Enable(self.reloadable
                            and not (self.thread and self.thread.active))),
            
            (mwx.ID_(111), "&Unload module", "Unload", Icon('delete'),
                lambda v: self.parent.unload_plug(self),
                lambda v: v.Enable(self.unloadable
                            and not (self.thread and self.thread.active))),
            (),
            (mwx.ID_(112), "&Dive into {!r}".format(self.__module__), "dive", Icon('core'),
                lambda v: self.parent.inspect_plug(self)),
        ]
        self.Bind(wx.EVT_CONTEXT_MENU, lambda v: Menu.Popup(self, self.menu))
        self.Bind(wx.EVT_WINDOW_DESTROY, self.OnDestroy)
        self.Bind(wx.EVT_SHOW, self.OnShow)
        
        try:
            self.Init()
        except Exception as e:
            traceback.print_exc()  # Failed to initialize the plug.
            if parent:
                bmp = wx.StaticBitmap(self, bitmap=Icon('!!!'))
                txt = wx.StaticText(self, label="Exception")
                txt.SetToolTip(str(e))
                self.layout((bmp, txt), row=2)
        try:
            if session:
                self.load_session(session)
        except Exception:
            traceback.print_exc()  # Failed to load the plug session.

    def Init(self):
        """Initialize layout before load_session (to be overridden)."""
        pass

    def load_session(self, session):
        """Restore settings from a session file (to be overridden)."""
        if 'params' in session:
            self.parameters = session['params']

    def save_session(self, session):
        """Save settings in a session file (to be overridden)."""
        if self.parameters:
            session['params'] = self.parameters

    def OnDestroy(self, evt):
        if evt.EventObject is self:
            if self.thread and self.thread.active:
                # self.thread.active = 0
                self.thread.Stop()
            del self.Arts
        evt.Skip()

    def OnShow(self, evt):
        if self and isinstance(self.Parent, aui.AuiNotebook):
            if evt.IsShown():
                self.handler('page_shown', self)
            else:
                self.handler('page_hidden', self)
        evt.Skip()

    Shown = property(
        lambda self: self.IsShown(),
        lambda self, v: self.Show(v))

    def IsShown(self):
        """Return True if the window is physically visible on the screen.
        
        (override) Equivalent to ``IsShownOnScreen``.
                   Note: The instance could be a page within a notebook.
        """
        # return self.pane.IsShown()
        return self.IsShownOnScreen()

    def Show(self, show=True, interactive=False):
        """Shows or hides the window.
        
        (override) Show associated pane window.
                   Note: This might be called from a thread.
        """
        wx.CallAfter(self.parent.show_pane, self, show, interactive)  # Use main thread.

    Drawn = property(
        lambda self: self.IsDrawn(),
        lambda self, v: self.Draw(v))

    def IsDrawn(self):
        return any(art.get_visible() for art in self.Arts)

    def Draw(self, show=None):
        """Draw artists.
        If show is None:default, draw only when the pane is visible.
        """
        if show is None:
            show = self.IsShown()
        if not self.Arts:
            return
        ## Arts may be belonging to graph, output, and any other windows.
        for art in self.Arts:
            art.set_visible(show)
        try:
            ## To avoid RuntimeError, check if canvas object has been deleted.
            ## @TODO: Multiple views are not assumed here.
            view = art.axes.figure.canvas.Parent
            view.draw_overlay()
        except Exception:
            # print(f"- Failed to draw Arts of {self.__module__};", e)
            del self.Arts


class Layer(LayerInterface, KnobCtrlPanel):
    """Graphman.Layer
    """
    def __init__(self, parent, session=None, **kwargs):
        KnobCtrlPanel.__init__(self, parent, **kwargs)
        LayerInterface.__init__(self, parent, session)


def _reloadable(cls):
    if cls.__module__ in ("__main__", "builtins"):
        return False
    module = sys.modules.get(cls.__module__)
    spec = getattr(module, "__spec__", None)
    return bool(spec and spec.origin not in ("built-in", "frozen"))


def _register__dummy_plug__(cls):
    cls.reloadable = _reloadable(cls)  # *scratch* の場合があるので先に判定する．
    
    if issubclass(cls, LayerInterface):
        # warn(f"Duplicate iniheritance of LayerInterface by {cls}.")
        return cls

    class _Plugin(cls, LayerInterface):
        def __init__(self, parent, session=None, **kwargs):
            cls.__init__(self, parent, **kwargs)
            LayerInterface.__init__(self, parent, session)
        Show = LayerInterface.Show
        IsShown = LayerInterface.IsShown

    _Plugin.__module__ = cls.__module__
    _Plugin.__qualname__ = cls.__qualname__
    _Plugin.__name__ = cls.__name__
    _Plugin.__doc__ = cls.__doc__
    return _Plugin


class Graph(GraphPlot):
    """GraphPlot (override) to better make use for graph manager
    
    Attributes:
        parent: Parent window (usually mainframe)
        loader: mainframe
    """
    ## for debug (internal use only)
    pane = property(lambda self: self.parent.get_pane(self))

    def __init__(self, parent, loader=None, **kwargs):
        GraphPlot.__init__(self, parent, **kwargs)
        
        self.parent = parent
        self.loader = loader or parent
        
        def dispatch(*v, **kw):
            """Fork events to the parent."""
            return self.parent.handler(self.handler.current_event, *v, **kw)
        
        def _draw():
            self.draw(internal_callback=False)
        
        self.handler.append({  # DNA<Graph>
            None : {
                    'focus_set' : [None, _F(self.loader.select_view, view=self)],
                   'page_shown' : [None, ],
                  'page_closed' : [None, ],
                  'pane_docked' : [None, _draw],
                'pane_undocked' : [None, _draw],
                 'resize_start' : [None, self.on_resize_start],
                   'resize_end' : [None, self.on_resize_end],
                 'text_dropped' : [None, dispatch],
                 'file_dropped' : [None, self.on_file_dropped],
            },
        })
        ## Accepts DnD.
        self.SetDropTarget(FileDropLoader(self))
        
        self.extra_artists = {}

    @property
    def overlay_artists(self):
        extra = [art for artists in self.extra_artists.values()
                     for art in artists]
        return super().overlay_artists + extra

    def hide_layers(self):
        for plug in self.parent.get_all_plugs():
            for art in plug.Arts:
                art.set_visible(0)
        del self.selector
        del self.markers
        del self.region
        self.draw()

    def on_file_dropped(self, files, pos=None):
        paths = []
        for fn in files:
            _name, ext = os.path.splitext(fn)
            if ext == '.py' or os.path.isdir(fn):
                self.parent.load_plug(fn, show=1,
                                      floating_pos=pos,
                                      force=wx.GetKeyState(wx.WXK_ALT))
            elif ext == '.jssn':
                self.parent.load_session(fn)
            elif ext == '.index':
                self.parent.import_frames_index(fn, self)
            else:
                paths.append(fn)  # image file just stacks to be loaded
        if paths:
            self.parent.load_frame(paths, self)
        return True

    def sync_from(self, other):
        a = self.frame
        b = other.frame
        if (a and b
              and a.unit == b.unit
              and a.buffer.shape == b.buffer.shape):
            self.frame.update_interpolation_mode()  # Substitutes internal_callback.
            self.xlim = other.xlim
            self.ylim = other.ylim
            self.draw(internal_callback=False)  # To avoid recursive calls.

    def on_resize_start(self):
        if self.frame:
            self.frame.set_visible(0)

    def on_resize_end(self):
        if self.frame:
            self.frame.set_visible(1)
        self.draw(internal_callback=False)

    ## --------------------------------
    ## Overridden buffer methods.
    ## --------------------------------

    def confirm_close(self, frames):
        n = sum(not frame.pathname for frame in frames)
        if n:
            s = 's' if n > 1 else ''
            if wx.MessageBox(  # Confirm closing the frame.
                    f"You are closing {n} unsaved frame{s}.\n\n"
                     "Continue closing?",
                    style=wx.YES_NO | wx.ICON_INFORMATION) != wx.YES:
                self.message("The close has been canceled.")
                return False
        return True

    def kill_buffer(self):
        """Delete a buffer; (override) confirm the action with a dialog."""
        if self.frame and self.confirm_close([self.frame]):
            GraphPlot.kill_buffer(self)
        self.SetFocus()

    def kill_all_buffers(self):
        """Delete all buffers; (override) confirm the action with a dialog."""
        if self.confirm_close(self.get_all_frames()):
            GraphPlot.kill_all_buffers(self)
        self.SetFocus()

    def kill_buffers(self, indices):
        """Delete buffers specified by indices."""
        if self.confirm_close([self.frames[i] for i in indices]):
            del self[indices]


class FileDropLoader(wx.DropTarget):
    """DnD loader for files and text.
    """
    def __init__(self, target):
        wx.DropTarget.__init__(self)
        
        self.target = target
        self.textdo = wx.TextDataObject()
        self.filedo = wx.FileDataObject()
        self.do = wx.DataObjectComposite()
        self.do.Add(self.textdo)
        self.do.Add(self.filedo)
        self.SetDataObject(self.do)

    def OnData(self, x, y, result):
        pos = self.target.ScreenPosition + (x, y)
        self.GetData()
        if self.textdo.Text:
            fn = self.textdo.Text
            res = self.target.handler("text_dropped", fn, pos)
            result = wx.DragCopy
            self.textdo.SetText("")
        else:
            fn = self.filedo.Filenames
            res = self.target.handler("file_dropped", fn, pos)
            self.filedo.SetData(wx.DF_FILENAME, None)
        if not res or not any(res):
            wx.MessageBox("No action defined for the dropped target.\n\n"
                         f"{fn!r}")
        return result


class Frame(mwx.Frame):
    """Graph and Plug manager frame
    
    Interfaces:
        1. pane window interface
        2. plugins interface
        3. load/save images
        4. open/close session
    """
    selected_view = property(lambda self: self._selected_view)

    def select_view(self, view):
        self._selected_view = view
        self.set_title(view.frame)

    @property
    def graphic_views(self):
        """View list [0] graph [1] output [2:] others (user-defined)."""
        return self._graphic_views

    @property
    def graphic_views_on_screen(self):
        return [w for w in self._graphic_views if w.IsShownOnScreen()]

    graphic_windows = graphic_views  # for backward compatibility
    graphic_windows_on_screen = graphic_views_on_screen  # for backward compatibility

    def __init__(self, *args, **kwargs):
        mwx.Frame.__init__(self, *args, **kwargs)
        
        self._mgr = aui.AuiManager()
        self._mgr.SetManagedWindow(self)
        self._mgr.SetDockSizeConstraint(0.5, 0.5)
        
        self.plugins = {}  # modules in the order of load/save
        
        self.session_file = None           # current session filename
        self.index_file = "results.index"  # default index filename
        
        self.graph = Graph(self, log=self.message, margin=None, name="graph")
        self.output = Graph(self, log=self.message, margin=None, name="output")
        
        self.histogram = Histogram(self, log=self.message, margin=None,
                                         size=(130, 65), name="histogram")
        self.histogram.attach(self.graph)
        self.histogram.attach(self.output)
        
        self._graphic_views = [
            self.graph,
            self.output,
        ]
        self.select_view(self.graph)
        
        self._mgr.AddPane(self.graph,
                          aui.AuiPaneInfo().CenterPane()
                             .Name("graph").Caption("graph").CaptionVisible(1))
        
        size = (200, 200)
        self._mgr.AddPane(self.output,
                          aui.AuiPaneInfo().Name("output").Caption("output")
                             .FloatingSize(size).MinSize(size).Right().Show(0))
        
        size = self.histogram.GetSize()
        self._mgr.AddPane(self.histogram,
                          aui.AuiPaneInfo().Name("histogram").Caption("histogram")
                             .FloatingSize(size).MinSize(size).Left().Show(0))
        
        self._mgr.Update()
        
        self._prev_docking_status = {}  # docking status of panes
        
        self.menubar["File"][0:0] = [
            (wx.ID_OPEN, "&Open\tCtrl-o", "Open file", Icon('book'),
                lambda v: self.load_frame()),
                
            (wx.ID_CLOSE, "&Close\tCtrl-k", "Kill buffer", Icon('book_blue'),
                lambda v: self.selected_view.kill_buffer(),
                lambda v: v.Enable(self.selected_view.frame is not None)),
                
            (wx.ID_CLOSE_ALL, "&Close all\tCtrl-Shift-k", "Kill all buffers", Icon('book_red'),
                lambda v: self.selected_view.kill_all_buffers(),
                lambda v: v.Enable(self.selected_view.frame is not None)),
                
            (wx.ID_SAVE, "&Save as\tCtrl-s", "Save buffer as", Icon('save'),
                lambda v: self.save_frame(),
                lambda v: v.Enable(self.selected_view.frame is not None)),
                
            (wx.ID_SAVEAS, "&Save as TIFFs\tCtrl-Shift-s", "Save buffers as a multi-page TIFF file", Icon('saveall'),
                lambda v: self.save_frames_as_tiff(),
                lambda v: v.Enable(self.selected_view.frame is not None)),
            (),
            # ("Index", (
            #     (mwx.ID_(11), "&Import index", "Import index file", Icon('open'),
            #         lambda v: self.import_frames_index()),
            #         
            #     (mwx.ID_(12), "&Export index", "Export index file", Icon('saveas'),
            #         lambda v: self.export_frames_index(),
            #         lambda v: v.Enable(self.selected_view.frame is not None)),
            #     )),
            # (),
            ("Session", (
                (mwx.ID_(15), "&Open session", "Open session file",
                    lambda v: self.load_session()),
                    
                (mwx.ID_(16), "&Save session", "Save session file",
                    lambda v: self.save_session()),
                    
                (mwx.ID_(17), "&Save session as", "Save session file as",
                    lambda v: self.save_session_as()),
                )),
            (),
            ("Options", []),  # reserved for optional app settings
            (),
            (mwx.ID_(13), "&Graph window\tF9", "Show graph window", wx.ITEM_CHECK,
                lambda v: self.show_pane(self.graph, v.IsChecked()),
                lambda v: v.Check(self.graph.IsShownOnScreen())),
                
            (mwx.ID_(14), "&Output window\tF10", "Show Output window", wx.ITEM_CHECK,
                lambda v: self.show_pane(self.output, v.IsChecked()),
                lambda v: v.Check(self.output.IsShownOnScreen())),
            (),
        ]
        self.menubar["Edit"] = [
            (wx.ID_COPY, "&Copy\tCtrl-c", "Copy buffer to clipboard", Icon('copy'),
                lambda v: self.selected_view.write_buffer_to_clipboard()),
                
            (wx.ID_PASTE, "&Paste\tCtrl-v", "Paste buffer from clipboard", Icon('paste'),
                lambda v: self.selected_view.read_buffer_from_clipboard()),
            (),
            (mwx.ID_(23), "Hide all &layers", "Hide all layers", Icon('xr'),
                lambda v: self.selected_view.hide_layers()),
            (),
            (mwx.ID_(24), "&Histogram\tCtrl-h", "Show histogram window", wx.ITEM_CHECK,
                lambda v: self.show_pane(self.histogram, v.IsChecked()),
                lambda v: v.Check(self.histogram.IsShownOnScreen())),
                
            (mwx.ID_(25), "&Invert color\tCtrl-i", "Invert colormap", wx.ITEM_CHECK,
                lambda v: self.selected_view.invert_cmap(),
                lambda v: v.Check(self.selected_view.get_cmapstr()[-2:] == "_r")),
        ]
        
        def _cmenu(i, name):
            return (mwx.ID_(30 + i), "&" + name, name, wx.ITEM_CHECK,
                lambda v: self.selected_view.set_cmapstr(name),
                lambda v: v.Check(self.selected_view.get_cmapstr() == name
                               or self.selected_view.get_cmapstr() == name+"_r"),
            )
        colours = [c for c in dir(cm) if c[-2:] != "_r"
                    and isinstance(getattr(cm, c), colors.LinearSegmentedColormap)]
        
        self.menubar["Edit"] += [
            (),
            # (mwx.ID_(26), "Default Color", "gray", wx.ITEM_CHECK,
            #     lambda v: self.selected_view.set_cmapstr('gray'),
            #     lambda v: v.Check(self.selected_view.get_cmapstr()[:4] == "gray")),
            #     
            ("Standard colors",
                [_cmenu(i, c) for i, c in enumerate(colours) if c.islower()]),
                
            ("Other colors",
                [_cmenu(i, c) for i, c in enumerate(colours) if not c.islower()]),
        ]
        
        self.menubar[Layer.MENU] = [
            (mwx.ID_(100), "&Load Plugs", "Load plugins", Icon('plugin'),
                self.OnLoadPlugins),
            
            (mwx.ID_(101), "&Quit Plugs\tCtrl-g", "Stop all plugin threads", Icon('exit'),
                self.Quit),
            (),
        ]
        self.menubar.reset()
        
        def show_frameview(frame):
            if not frame.parent.IsShownOnScreen():
                wx.CallAfter(self.show_pane, frame.parent)
        
        self.graph.handler.append({  # DNA<Graph:Frame>
            None : {
                  'frame_shown' : [None, self.set_title],
                 'frame_loaded' : [None, show_frameview],
               'frame_modified' : [None, show_frameview],
               'frame_selected' : [None, self.set_title],
                  'canvas_draw' : [None, lambda v: self.output.sync_from(self.graph)],
            },
        })
        self.output.handler.append({  # DNA<Graph:Frame>
            None : {
                  'frame_shown' : [None, self.set_title],
                 'frame_loaded' : [None, show_frameview],
               'frame_modified' : [None, show_frameview],
               'frame_selected' : [None, self.set_title],
                  'canvas_draw' : [None, lambda v: self.graph.sync_from(self.output)],
            },
        })
        
        ## Add main-menu to context-menu.
        self.graph.menu += self.menubar["Edit"][2:4]
        self.output.menu += self.menubar["Edit"][2:4]
        
        self._mgr.Bind(aui.EVT_AUI_PANE_CLOSE, self.OnPaneClose)
        
        self.Bind(wx.EVT_WINDOW_CREATE, self.OnCreate)
        self.Bind(wx.EVT_WINDOW_DESTROY, self.OnDestroy)
        self.Bind(wx.EVT_ACTIVATE, self.OnActivate)
        self.Bind(wx.EVT_CLOSE, self.OnClose)
        
        self.Bind(wx.EVT_MOVE_START, self.OnMoveStart)
        self.Bind(wx.EVT_MOVE_END, self.OnMoveEnd)
        
        ## Custom Key Bindings.
        self.define_key('* C-g', self.Quit)
        
        @self.shellframe.define_key('* C-g')
        def quit(evt):
            """Dispatch quit to the main Frame."""
            self.handler('C-g pressed', evt)
        
        ## Accepts DnD.
        self.SetDropTarget(FileDropLoader(self.graph))
        
        self.Init()

    def set_title(self, frame):
        ssn = os.path.basename(self.session_file or '--')
        ssn, _ = os.path.splitext(ssn)
        name = (frame.pathname or frame.name) if frame else ''
        self.SetTitle("{}@{} - [{}] {}".format(self.Name, platform.node(), ssn, name))

    def Init(self):
        ## Add useful built-in functions and self methods.
        builtins.require = self.require
        builtins.register = self.register
        
        ## maplotlib (in-shell use only).
        builtins.imshow = imshow
        builtins.plot = plot
        builtins.mplot = mplot
        builtins.scatter = scatter
        builtins.clear = clear

    def Destroy(self):
        ## Remove built-in functions and self methods.
        try:
            del builtins.require
            del builtins.register
        except AttributeError:
            pass
        self._mgr.UnInit()
        return mwx.Frame.Destroy(self)

    def _update_moving_status(self, status):
        ## リサイズイベントを送出する．
        for pane in self._mgr.GetAllPanes():
            try:
                if pane.IsDocked() and pane.IsShown():
                    pane.window.handler('resize_start' if status else 'resize_end')
            except AttributeError:
                pass

    def _update_docking_status(self):
        ## ドッキング状態を更新し，ドッキングイベントを送出する．
        ## フローティングウィンドウにリサイズイベントをバインドする．
        for pane in self._mgr.GetAllPanes():
            status = pane.IsDocked()
            prev = self._prev_docking_status.get(pane.name)
            if prev is None or prev != status:
                self._prev_docking_status[pane.name] = status
                try:
                    pane.window.handler("pane_docked" if status else "pane_undocked")
                    if not status:
                        ## The pane is undocked and reparented to a new AuiFloatingFrame.
                        ## Late binding of closure variable `win` in lambdas.
                        def _bind_move_events(win):
                            assert isinstance(win.TopLevelParent, aui.AuiFloatingFrame)
                            win.TopLevelParent.Bind(wx.EVT_MOVE_START, lambda v: win.handler('resize_start'))
                            win.TopLevelParent.Bind(wx.EVT_MOVE_END, lambda v: win.handler('resize_end'))
                        _bind_move_events(pane.window)
                except AttributeError:
                    pass

    def OnMoveStart(self, evt):
        self._update_moving_status(True)
        evt.Skip()

    def OnMoveEnd(self, evt):
        self._update_moving_status(False)
        evt.Skip()

    def OnCreate(self, evt):
        if evt.EventObject is not self:
            wx.CallAfter(self._update_docking_status)  # Use post-call to access TopLevelParent
        evt.Skip()

    def OnDestroy(self, evt):
        if evt.EventObject is not self:
            wx.CallAfter(self._update_docking_status)  # Use post-call to access TopLevelParent
        evt.Skip()

    def OnActivate(self, evt):  # <wx._core.ActivateEvent>
        if self and evt.Active:
            self.set_title(self.selected_view.frame)

    def OnClose(self, evt):  # <wx._core.CloseEvent>
        ssn = os.path.basename(self.session_file or '--')
        with wx.MessageDialog(self,  # Confirm close.
                "Do you want to save session before closing program?",
                "{}@{} - [{}]".format(self.Name, platform.node(), ssn),
                style=wx.YES_NO | wx.CANCEL | wx.ICON_INFORMATION) as dlg:
            ret = dlg.ShowModal()
            if ret == wx.ID_YES:
                self.save_session()
            elif ret == wx.ID_CANCEL:
                evt.Veto()
                return
        n = sum(bool(plug.thread and plug.thread.active) for plug in self.get_all_plugs())
        if n:
            s = 's' if n > 1 else ''
            if wx.MessageBox(  # Confirm closing the thread.
                    f"Currently running {n} thread{s}.\n\n"
                     "Continue closing?",
                    style=wx.YES_NO | wx.ICON_INFORMATION) != wx.YES:
                self.message("The close has been canceled.")
                evt.Veto()
                return
            self.Quit()
        n = sum(not frame.pathname for frame in self.graph.get_all_frames())
        if n:
            s = 's' if n > 1 else ''
            if wx.MessageBox(  # Confirm closing the frame.
                    f"You are closing {n} unsaved frame{s}.\n\n"
                     "Continue closing?",
                    style=wx.YES_NO | wx.ICON_INFORMATION) != wx.YES:
                self.message("The close has been canceled.")
                evt.Veto()
                return
        evt.Skip()

    ## --------------------------------
    ## pane window interface.
    ## --------------------------------

    def get_pane(self, name):
        """Get named pane or notebook pane.
        
        Args:
            name: plug name or object.
        """
        plug = self.get_plug(name)
        if plug:
            name = plug.category or plug
        if name:
            return self._mgr.GetPane(name)

    def show_pane(self, name, show=True, interactive=False):
        """Show named pane or notebook pane.
        
        Args:
            name: plug name or object.
            show: Show or hide the pane window.
            interactive: If True, modifier keys can be used to reset or reload
                         the plugin when showing the pane:
                         - [S-menu] Reset floating position.
                         - [M-S-menu] Reload plugin.
        """
        pane = self.get_pane(name)
        if not pane.IsOk():
            return
        
        ## Set the graph and output window sizes to half & half.
        ## ドッキング時に再計算される．
        if name == "output" or name is self.output:
            w, h = self.graph.GetClientSize()
            pane.best_size = (w//2 - 3, h)  # 分割線幅補正 -12pix (Windows only ?)
        
        ## Force Layer windows to show.
        if interactive:
            ## [M-S-menu] Reload plugin
            if wx.GetKeyState(wx.WXK_ALT) and wx.GetKeyState(wx.WXK_SHIFT):
                self.reload_plug(name)
                pane = self.get_pane(name)
                show = True
            
            ## [S-menu] Reset floating position of a stray window.
            if wx.GetKeyState(wx.WXK_SHIFT):
                pane.floating_pos = wx.GetMousePosition()
                pane.Float()
                show = True
        
        plug = self.get_plug(name)  # -> None if pane.window is a Graph
        win = pane.window
        try:
            shown = plug.IsShown()
        except AttributeError:
            shown = pane.IsShown()
        
        if show and not shown:
            if isinstance(win, aui.AuiNotebook):
                j = win.GetPageIndex(plug)
                if j != win.Selection:
                    win.Selection = j  # the focus moves => [EVT_SHOW]
                else:
                    plug.handler('page_shown', plug)
            else:
                win.handler('page_shown', win)
            if plug:
                plug.SetFocus()  # for plugins only (not for Graph)
        elif not show and shown:
            if isinstance(win, aui.AuiNotebook):
                for plug in win.get_pages():
                    plug.handler('page_closed', plug)
            else:
                win.handler('page_closed', win)
        
        ## Modify the floating position of the pane when displayed.
        ## Note: This is a known bug in wxWidgets 3.17 -- 3.20,
        ##       and will be fixed in wx ver 4.2.1.
        if wx.Display.GetFromWindow(pane.window) == -1:
            pane.floating_pos = wx.GetMousePosition()
        
        pane.Show(show)
        self._mgr.Update()
        return (show != shown)

    def update_pane(self, name, **props):
        """Update the layout of the pane (internal use only).
        
        Note:
            This is called automatically from load_plug,
            and should not be called directly from user.
        """
        pane = self.get_pane(name)
        for k, v in props.items():
            if v is not None:
                setattr(pane, k, v)
        
        plug = self.get_plug(name)
        if plug:
            dockable = plug.dockable
            if not isinstance(dockable, bool):
                pane.dock_direction = dockable
            if not plug.caption:
                pane.CaptionVisible(False)
                pane.Gripper(dockable not in (0, 5))  # Show a grip instead of caption bar.
            pane.Dockable(dockable)
        
        if not pane.dock_direction:
            pane.Float()

    def OnPaneClose(self, evt):  # <wx.aui.AuiManagerEvent>
        pane = evt.GetPane()
        win = pane.window
        if isinstance(win, aui.AuiNotebook):
            for plug in win.get_pages():
                plug.handler('page_closed', plug)
        else:
            win.handler('page_closed', win)
        evt.Skip(False)  # Don't skip to avoid being called twice.

    ## --------------------------------
    ## Plug-in interface.
    ## --------------------------------

    def register(self, cls=None, **kwargs):
        """Decorator of plugin class register."""
        if cls is None:
            return lambda f: self.register(f, **kwargs)
        self.load_plug(cls, force=1, show=1, **kwargs)
        return cls

    def require(self, name):
        """Get named plug window.
        If not found, try to load it once.
        
        Note:
            When called in thread, the display of AuiPane might be broken.
            Reload this from menu with [C-M-S] key after the thread exits.
        """
        plug = self.get_plug(name)
        if not plug:
            if self.load_plug(name) is not False:
                return self.get_plug(name)
        return plug

    def get_plug(self, name):
        """Get named plug window."""
        if isinstance(name, str):
            if name.endswith(".py"):
                name, _ = os.path.splitext(os.path.basename(name))
            if name in self.plugins:
                return self.plugins[name].__plug__
        elif isinstance(name, LayerInterface):
            # return name
            return next((x for x in self.get_all_plugs() if x is name), None)

    def get_all_plugs(self):
        for _name, module in self.plugins.items():
            yield module.__plug__

    def load_plug(self, root, session=None, force=False, show=False,
                        dock=False, floating_pos=None, floating_size=None,
                        **kwargs):
        """Load plugin.
        
        Args:
            root: plugin <Layer> module, or name of the module.
                  Any wx.Window object can be specified (as dummy-plug).
                  However, do not use this mode in release versions.
            session: Conditions for initializing the plug and starting session
            force: force loading even if it is already loaded
            show: the pane is shown after loaded
            dock: dock_direction:int (1:top, 2:right, 3:bottom, 4:left, 5:center)
            floating_pos: posision of floating window
            floating_size: size of floating window
            **kwargs: keywords for plugin <Layer>
        
        Returns:
            None if succeeded else False
        """
        props = dict(dock_direction=dock,
                     floating_pos=floating_pos,
                     floating_size=floating_size)
        
        if inspect.ismodule(root):
            name = root.__name__
        elif inspect.isclass(root):
            name = root.__module__
        else:
            name = root
        
        dirname_, name = os.path.split(name)  # if the name is full-path:str
        if name.endswith(".py"):
            name = name[:-3]
        
        if not force:
            ## 文字列参照 (full-path) による重複ロードを避ける．
            module = next((v for v in self.plugins.values()
                                   if root == getattr(v, "__file__", None)), None)
            if module:
                plug = module.__plug__
            else:
                plug = self.get_plug(name)
            ## Check if the named plug is already loaded.
            if plug:
                self.update_pane(name, **props)
                self.show_pane(name, show)
                try:
                    if session:
                        plug.load_session(session)
                except Exception:
                    traceback.print_exc()  # Failed to load the plug session.
                return None
        
        ## Update the include-path to load the module correctly.
        if os.path.isdir(dirname_):
            if dirname_ in sys.path:
                sys.path.remove(dirname_)
            sys.path.insert(0, dirname_)
        elif dirname_:
            print(f"- No such directory {dirname_!r}.")
            return False
        
        ## Load or reload the module.
        try:
            if inspect.isclass(root):
                module = sys.modules[name]  # The root module is already imported.
            elif name in sys.modules:
                module = reload(sys.modules[name])
            else:
                module = import_module(name)
        except Exception as e:
            traceback.print_exc()
            self.post_msgbox(str(e), f"Failed to import {name!r}.", style=wx.ICON_ERROR)
            return False
        
        ## Check if the module has a Plugin attribute.
        try:
            if inspect.isclass(root):
                module.__dummy_plug__ = root.__name__  # Store the dummy plug name.
                Plugin = _register__dummy_plug__(root)
            elif hasattr(module, '__dummy_plug__'):
                root = getattr(module, module.__dummy_plug__)  # Restore the dummy plug name.
                Plugin = _register__dummy_plug__(root)
            else:
                Plugin = module.Plugin
        except AttributeError as e:
            traceback.print_exc()
            self.post_msgbox(str(e), f"Failed to load {name!r}.", style=wx.ICON_ERROR)
            return False
        
        ## Ensure that the module plugin name is unique.
        try:
            pane = self._mgr.GetPane(Plugin.category)  # Check if <pane:title> is already registered.
            if pane.IsOk():
                if not isinstance(pane.window, aui.AuiNotebook):
                    raise NameError("notebook name must not be the same as any other plugin")
            
            pane = self.get_pane(name)  # Check if <pane:name> is already registered.
            if pane.IsOk():
                if name not in self.plugins:
                    raise NameError("plugin name must not be the same as any other pane")
        except NameError as e:
            traceback.print_exc()
            self.post_msgbox(str(e), f"Failed to plug in {name!r}.", style=wx.ICON_ERROR)
            return False
        
        ## Unload the plugin if loaded.
        if pane.IsOk():
            show = show or pane.IsShown()
            props.update(
                dock_direction=pane.dock_direction if pane.IsDocked() else 0,
                dock_proportion=pane.dock_proportion,
                dock_layer=pane.dock_layer,
                dock_pos=pane.dock_pos,
                dock_row=pane.dock_row,
                floating_pos=floating_pos or pane.floating_pos[:],     # copy unloading pane list
                floating_size=floating_size or pane.floating_size[:],  # copy unloading pane list
            )
            self.unload_plug(name)
        
        ## Create the plugin object.
        try:
            plug = Plugin(self, session, name=name, **kwargs)  # name => plug.Name
        except Exception as e:
            traceback.print_exc()
            self.post_msgbox(str(e), f"Failed to create a Plugin for {name!r}.", style=wx.ICON_ERROR)
            return False
        
        ## Create pane or notebook pane.
        caption = plug.caption if isinstance(plug.caption, str) else name
        title = plug.category
        if title:
            pane = self._mgr.GetPane(title)
            if pane.IsOk():
                nb = pane.window
                nb.AddPage(plug, caption)
            else:
                size = plug.GetSize() + (2, 30)  # padding for notebook
                nb = AuiNotebook(self, name=title)
                nb.AddPage(plug, caption)
                self._mgr.AddPane(nb, aui.AuiPaneInfo()
                                         .Name(title).Caption(title)
                                         .FloatingSize(size).MinSize(size).Show(0))
            j = nb.GetPageIndex(plug)
            tips = "[{}]\n{}".format(plug.__module__, plug.__doc__)
            nb.SetPageToolTip(j, tips.strip())
        else:
            nb = None
            size = plug.GetSize()
            self._mgr.AddPane(plug, aui.AuiPaneInfo()
                                       .Name(name).Caption(caption)
                                       .FloatingSize(size).MinSize(size).Show(0))
        
        ## Add to the list after the plug is created successfully.
        self.plugins[name] = module
        
        ## Set reference of a plug (one module, one plugin).
        module.__plug__ = plug
        
        self.update_pane(name, **props)
        self.show_pane(name, show)
        
        ## Create a menu.
        plug.__Menu_item = None
        
        ## Give the module a unique index to the module
        if not hasattr(module, 'ID_'):
            module.ID_ = wx.NewIdRef()
        
        if plug.menukey:
            menu, sep, tail = plug.menukey.rpartition('/')
            menu = menu or Layer.MENU
            text = tail or plug.__module__
            hint = (plug.__doc__ or name).strip().splitlines()[0]
            plug.__Menu_item = (
                module.ID_, text, hint, wx.ITEM_CHECK,
                lambda v: (self.update_pane(name),
                           self.show_pane(name, v.IsChecked(), interactive=1)),
                lambda v: v.Check(plug.IsShown()),
            )
            if menu not in self.menubar:
                self.menubar[menu] = []
            self.menubar[menu] += [plug.__Menu_item]
            self.menubar.update(menu)
        
        self.handler('plug_loaded', plug)
        return plug

    def unload_plug(self, name):
        """Unload plugin and detach the pane from UI manager."""
        plug = self.get_plug(name)
        if not plug:
            print(f"- {name!r} is not listed in plugins.")
            return
        
        del self.plugins[plug.Name]
        
        if plug.__Menu_item:
            menu, sep, tail = plug.menukey.rpartition('/')
            menu = menu or Layer.MENU
            self.menubar[menu].remove(plug.__Menu_item)
            self.menubar.update(menu)
        
        if isinstance(plug.Parent, aui.AuiNotebook):
            nb = plug.Parent
            j = nb.GetPageIndex(plug)
            nb.RemovePage(j)  # just remove page
            # nb.DeletePage(j)  # Destroys plug object too.
        else:
            nb = None
            self._mgr.DetachPane(plug)
            self._mgr.Update()
        
        self.handler('plug_unloaded', plug)
        plug.handler('page_closed', plug)  # (even if not shown)
        plug.Destroy()
        
        if nb and not nb.PageCount:
            self._mgr.DetachPane(nb)  # detach notebook pane
            self._mgr.Update()
            nb.Destroy()

    def reload_plug(self, name):
        """Reload plugin."""
        plug = self.get_plug(name)
        if not plug:
            print(f"- {name!r} is not listed in plugins.")
            return
        
        session = {}
        try:
            print(f"Reloading {plug}...")
            plug.save_session(session)
        except Exception:
            traceback.print_exc()  # Failed to save the plug session.
        
        new_plug = self.load_plug(plug.__module__, force=1, session=session)
        
        ## Update shell.target --> new plug.
        for shell in self.shellframe.get_all_shells(plug):
            shell.handler('shell_activated', shell)
        return new_plug

    def inspect_plug(self, name):
        """Dive into the process to inspect plugs in the shell."""
        plug = self.get_plug(name)
        if not plug:
            print(f"- {name!r} is not listed in plugins.")
            return
        
        others = list(self.shellframe.get_all_shells(plug))  # Check if the plug-shell exists.
        shell = self.shellframe.clone_shell(plug)
        name = plug.Name  # init(shell) で名前を参照するため再定義する
        
        if not others:
            @shell.handler.bind("shell_activated")
            def init(shell):
                nonlocal plug
                _plug = self.get_plug(name)
                if _plug is not plug:
                    shell.target = _plug or self  # Reset the target to the reloaded plug.
                plug = _plug
            init(shell)
        self.shellframe.Show()

    def OnLoadPlugins(self, evt):
        with wx.FileDialog(self, "Load a plugin file",
                wildcard="Python file (*.py)|*.py",
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                for path in dlg.Paths:
                    self.load_plug(path)

    def Quit(self, evt=None):
        """Stop all Layer threads."""
        for plug in self.get_all_plugs():
            thread = plug.thread  # Note: thread can be None or shared.
            if thread and thread.active:
                # thread.active = 0
                thread.Stop()

    ## --------------------------------
    ## load/save index file.
    ## --------------------------------

    def import_frames_index(self, filename=None, view=None):
        """Load frames from the index file.
        If no view is given, the currently selected view is used.
        """
        if not view:
            view = self.selected_view
        
        if not filename:
            default_path = view.frame.pathname if view.frame else None
            with wx.FileDialog(self, f"Import frames into {view.Name} view from an index file.",
                    defaultDir=os.path.dirname(default_path or ''),
                    defaultFile=self.index_file,
                    wildcard="Index (*.index)|*.index|"
                             "ALL files (*.*)|*.*",
                    style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                filename = dlg.Path
        
        res, mis = self.read_attributes(filename)
        
        paths = [attr['pathname'] for attr in res.values()]
        frames = self.load_buffer(paths, view)
        if frames:
            for frame in frames:
                frame.update_attr(res.get(frame.name) or res.get(frame.basename))
        else:
            self.post_msgbox("No frames were imported.")
        
        n = len(frames)
        print(self.message(
            "{} frames were imported, "
            "{} files were skipped, "
            "{} files are missing.".format(n, len(res)-n, len(mis))
        ))

    def export_frames_index(self, filename=None, frames=None):
        """Save frames to the index file.
        If no frames are given, all frames in the currently selected view are used.
        """
        if not frames:
            frames = list(self.selected_view.get_all_frames())
            if not frames:
                return None
        
        if not filename:
            default_path = frames[0].pathname
            with wx.FileDialog(self, f"Export {len(frames)} frames to an index file.",
                    defaultDir=os.path.dirname(default_path or ''),
                    defaultFile=self.index_file,
                    wildcard="Index (*.index)|*.index",
                    style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                filename = dlg.Path
        
        savedir = os.path.dirname(filename)
        output_frames = []
        for frame in frames:
            fn = frame.pathname
            if not fn or not os.path.exists(fn):
                fn = os.path.join(savedir, fix_fnchars(frame.name))
                if not fn.endswith('.tif'):
                    fn += '.tif'
                ## ファイルが存在しなければ新規作成，
                ## 存在していてもファイルに関連付けられていなければ上書き．
                if not os.path.exists(fn) or not frame.pathname:
                    frame = self.save_buffer(fn, frame)
            if frame:
                output_frames.append(frame)
        if not output_frames:
            self.post_msgbox("No frames were exported.")
        
        res, mis = self.write_attributes(filename, output_frames)
        n = len(output_frames)
        print(self.message(
            "{} frames were exported, "
            "{} files were skipped, "
            "{} files are missing.".format(n, len(res)-n, len(mis))
        ))

    ## --------------------------------
    ## load/save frames and attributes.
    ## --------------------------------
    wildcards = [
        "TIF file (*.tif)|*.tif",
         "ALL files (*.*)|*.*",
    ]

    def read_attributes(self, filename, check_path=True):
        """Read attributes from a file (internal use only).
        
        Returns:
            res: <dict> Successfully loaded attribute information.
            mis: <dict> Attributes whose file paths were missing.
        """
        def dt_parser(dct):
            for k, v in dct.items():
                if isinstance(v, str):
                    try:
                        dct[k] = datetime.fromisoformat(v)
                    except Exception:
                        pass
            return dct
        try:
            res = {}
            mis = {}
            savedir = os.path.dirname(filename)
            with open(filename) as i:
                s = i.read()
                try:
                    res.update(json.loads(s, object_hook=dt_parser))  # Read res safely.
                except json.decoder.JSONDecodeError:
                    res.update(eval(s))  # Read as tuple (deprecated).
            
            if check_path:
                for name, attr in tuple(res.items()):
                    fn = os.path.join(savedir, name)  # Search by relpath (saved dir/name).
                    if os.path.exists(fn):
                        attr['pathname'] = fn  # If found, update the path.
                    else:
                        fn = attr.get('pathname')  # If not found, check for the recorded path.
                        if not fn or not os.path.exists(fn):
                            mis[name] = res.pop(name)  # pop missing items
        except FileNotFoundError:
            pass
        except Exception as e:
            self.post_msgbox(str(e), "Failed to read attributes.", style=wx.ICON_ERROR)
        return res, mis

    def write_attributes(self, filename, frames, merge_data=True):
        """Write attributes to a file (internal use only).
        
        Returns:
            res: <dict> Successfully loaded attribute information.
            mis: <dict> Attributes whose file paths were missing.
        """
        def dt_converter(obj):
            ## Convert non-JSON-serializable objects into JSON-friendly values.
            if isinstance(obj, datetime):
                return obj.isoformat()
            if isinstance(obj, (bytes, bytearray, memoryview)):
                return bytes(obj).decode("utf-8", errors="replace")
            if isinstance(obj, np.ndarray):
                return obj.tolist()
            if isinstance(obj, np.generic):
                return obj.item()
            raise TypeError(f"{type(obj).__name__} is not JSON serializable")
        
        try:
            new = dict((frame.name, frame.attributes) for frame in frames)
            mis = {}
            if merge_data:
                res, mis = self.read_attributes(filename)
                ## Merge existing attributes from `res` to `new`,
                ## while keeping the order and values from `frames` (new) priority.
                for name, attr in res.items():
                    if name not in new:
                        new[name] = attr
            
            with open(filename, 'w') as o:
                # print(pformat(tuple(new.items())), file=o)  # Write as tuple (deprecated).
                json.dump(new, o, indent=2, default=dt_converter)
        except Exception as e:
            self.post_msgbox(str(e), "Failed to write attributes.", style=wx.ICON_ERROR)
        return new, mis

    def load_frame(self, paths=None, view=None):
        """Load frames and their attributes from files into the view window."""
        if not view:
            view = self.selected_view
        
        if isinstance(paths, str):  # for single frame
            paths = [paths]
        
        if paths is None:
            default_path = view.frame.pathname if view.frame else None
            with wx.FileDialog(self, "Open image files",
                    defaultDir=os.path.dirname(default_path or ''),
                    defaultFile='',
                    wildcard='|'.join(self.wildcards),
                    style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                paths = dlg.Paths
        
        frames = self.load_buffer(paths, view)
        if frames:
            saved_results = {}
            for frame in frames:
                if frame.pathname.endswith('>'):  # *dummy-path*
                    continue
                ## Compile attributes from index files located in each frame path.
                savedir = os.path.dirname(frame.pathname)
                if savedir not in saved_results:
                    fn = os.path.join(savedir, self.index_file)
                    res, mis = self.read_attributes(fn)
                    saved_results[savedir] = res
                res = saved_results[savedir]
                frame.update_attr(res.get(frame.name) or res.get(frame.basename))
        return frames

    def save_frame(self, path=None, frame=None):
        """Save the frame and its attributes to a file."""
        if not frame:
            frame = self.selected_view.frame
            if not frame:
                return None
        
        if not path:
            default_path = frame.pathname
            with wx.FileDialog(self, "Save buffer as",
                    defaultDir=os.path.dirname(default_path or ''),
                    defaultFile=fix_fnchars(frame.name),
                    wildcard='|'.join(self.wildcards),
                    style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                path = dlg.Path
        
        frame = self.save_buffer(path, frame)
        if frame:
            savedir = os.path.dirname(frame.pathname)
            fn = os.path.join(savedir, self.index_file)
            res, mis = self.write_attributes(fn, [frame])
        return frame

    def save_frames_as_tiff(self, path=None, frames=None):
        """Save frames to a multi-page TIFF file."""
        if not frames:
            frames = list(self.selected_view.get_all_frames())
            if not frames:
                return None
        
        if not path:
            with wx.FileDialog(self, f"Save {len(frames)} frames to a multi-page TIFF file...",
                    defaultFile="Stack-image",
                    wildcard="TIF file (*.tif)|*.tif",
                    style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return None
                path = dlg.Path
        _name, ext = os.path.splitext(path)
        if ext != ".tif":
            path += ".tif"
        
        try:
            n = len(frames)
            name = os.path.basename(path)
            self.message("Saving {!r}...".format(name))
            with wx.BusyInfo(f"One moment please, saving {n} frames to\n{path!r}..."):
                stack = [Image.fromarray(frame.buffer) for frame in frames]
                stack[0].save(path,
                              save_all=True,
                              compression="tiff_deflate",  # cf. tiff_lzw
                              append_images=stack[1:])
            d = len(str(n))
            for j, frame in enumerate(frames):
                frame.pathname = path + f"<{j:0{d}}>"  # *dummy-path*
            ## Multi-page TIFF 同名のインデクスファイルに属性を書き出す．
            self.write_attributes(path[:-4] + ".index", frames, merge_data=False)
            self.message("\b done.")
            return True
        except Exception as e:
            self.message("\b failed.")
            self.post_msgbox(str(e), "Failed to save frames to a multi-page TIFF file", style=wx.ICON_ERROR)
            return False

    ## --------------------------------
    ## load/save images.
    ## --------------------------------

    @staticmethod
    def read_buffer(path):
        """Read buffer from a file (to be overridden)."""
        buf = Image.open(path)
        info = {}
        # if buf.mode[:3] == 'RGB':   # カラー画像には対応しない．
        #     buf = buf.convert('L')  # ここでグレースケールに変換する．
        # return np.asarray(buf), info  # ref
        # return np.array(buf), info  # copy
        return buf, info

    @staticmethod
    def write_buffer(path, buf):
        """Write buffer to a file (to be overridden)."""
        try:
            img = Image.fromarray(buf)
            img.save(path)  # PIL saves as L, I, F, and RGB.
        except PermissionError:
            raise
        except OSError:  # cannot write mode L, I, F as BMP, etc.
            if os.path.exists(path):
                os.remove(path)
            raise

    @ignore(ResourceWarning)
    def load_buffer(self, paths, view):
        """Load frame buffers from paths into the view window (internal use only)."""
        frames = []
        frame = None
        paths = list(dict.fromkeys(paths))  # 順序を保って重複を除く．
        try:
            self.Raise()
            for i, path in enumerate(paths):
                name = os.path.basename(path)
                self.message("Loading {!r} ({} of {})...".format(name, i+1, len(paths)))
                try:
                    buf, info = self.read_buffer(path)
                except Image.UnidentifiedImageError:
                    retvals = self.handler('unknown_format', path)
                    if retvals and any(retvals):
                        continue
                    raise  # no context or no handlers or cannot identify image file
                except FileNotFoundError as e:
                    print(e)
                    continue
                
                if isinstance(buf, TiffImageFile) and buf.n_frames > 1:
                    ## Multi-page TIFF 同名のインデクスファイルから属性を読み出す．
                    res, mis = self.read_attributes(path[:-4] + ".index", check_path=False)
                    items = list({**res, **mis}.items())
                    n = buf.n_frames
                    d = len(str(n))
                    for j in range(n):
                        self.message("Loading {!r} [{} of {} pages]...".format(name, j+1, n))
                        buf.seek(j)
                        if items:
                            page_name, info = items[j]  # original buffer name and attributes
                        else:
                            page_name = name + f"<{j:0{d}}>"  # default buffer name
                        info['pathname'] = path + f"<{j:0{d}}>"  # *dummy-path*
                        frame = view.load(buf, page_name, show=0, **info)
                        frames.append(frame)
                else:
                    frame = view.load(buf, name, show=0, pathname=path, **info)
                    frames.append(frame)
            self.message("\b done.")
        except Exception as e:
            self.message("\b failed.")
            self.post_msgbox(str(e), "Failed to load buffer", style=wx.ICON_ERROR)
        
        view.select(frame)
        return frames

    def save_buffer(self, path, frame):
        """Save frame buffer to a file (internal use only)."""
        try:
            name = os.path.basename(path)
            self.message("Saving {!r}...".format(name))
            self.write_buffer(path, frame.buffer)
            frame.name = name
            frame.pathname = path
            self.message("\b done.")
            return frame
        except ValueError:
            ## ValueError('unknown file extension')
            if not path.endswith('.tif'):
                return self.save_buffer(path + '.tif', frame)
            raise
        except Exception as e:
            self.message("\b failed.")
            self.post_msgbox(str(e), "Failed to save buffer", style=wx.ICON_ERROR)
            return None

    ## --------------------------------
    ## load/save session.
    ## --------------------------------

    def load_session(self, filename=None, flush=True):
        """Load session from a file."""
        if not filename:
            with wx.FileDialog(self, "Load session",
                    wildcard="Session file (*.jssn)|*.jssn",
                    style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_CHANGE_DIR) as dlg:
                if dlg.ShowModal() != wx.ID_OK:
                    return
                filename = dlg.Path
        
        if flush:
            for name in list(self.plugins):  # plugins:dict mutates during iteration
                self.unload_plug(name)
            del self.graph[:]
            del self.output[:]
        
        self.session_file = os.path.abspath(filename)
        
        ## Load the session in the shell.
        self.message("Loading session from {!r}...".format(self.session_file))
        
        shell = self.shellframe.rootshell
        shell.locals.update({
            'np' : np,
            'nan': np.nan,
            'inf': np.inf,
        })
        with open(self.session_file) as i:
            shell.Execute(i.read())
        self._mgr.Update()
        self.menubar.reset()
        
        ## Reposition the window if it is not on the desktop.
        if wx.Display.GetFromWindow(self) == -1:
            self.Position = (0, 0)
        
        ## LoadPerspective => 表示状態の不整合．手動でイベントを発生させる．
        for pane in self._mgr.GetAllPanes():
            if pane.IsShown():
                win = pane.window
                if isinstance(win, aui.AuiNotebook):
                    win = win.CurrentPage
                win.handler('page_shown', win)
        
        self.message("\b done.")

    def save_session_as(self):
        """Save session as a new file."""
        with wx.FileDialog(self, "Save session as",
                defaultDir=os.path.dirname(self.session_file or ''),
                defaultFile=os.path.basename(self.session_file or ''),
                wildcard="Session file (*.jssn)|*.jssn",
                style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT | wx.FD_CHANGE_DIR) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                self.session_file = dlg.Path
                self.save_session()

    def save_session(self):
        """Save session to a file."""
        if not self.session_file:
            return self.save_session_as()
        
        self.message("Saving session to {!r}...".format(self.session_file))
        
        with open(self.session_file, 'w') as o,\
          np.printoptions(threshold=inf):  # printing all(inf) elements
            o.write("#! Session file (This file is generated automatically)\n")
            o.write("self.SetSize({})\n".format(self.Size))
            o.write("self.SetPosition({})\n".format(self.Position))
            
            for name, module in self.plugins.items():
                plug = self.get_plug(name)
                filename = getattr(module, "__file__", "")
                if not plug or not os.path.exists(filename):
                    print(f"Skipping dummy plugin {name!r}...")
                    continue
                if hasattr(module, '__path__'):  # is the module a package?
                    filename = os.path.dirname(filename)
                session = {}
                try:
                    plug.save_session(session)
                except Exception:
                    traceback.print_exc()  # Failed to save the plug session.
                o.write("self.load_plug({!r}, session={})\n".format(filename, session))
            o.write("self._mgr.LoadPerspective({!r})\n".format(self._mgr.SavePerspective()))
            
            def _save(view):
                paths = [frame.pathname for frame in view.get_all_frames() if frame.pathname]
                paths = [fn for fn in paths if not fn.endswith('>')]  # *dummy-path* 除外
                # o.write(f"self.{view.Name}.unit = {view.unit:g}\n")
                o.write(f"self.load_frame({paths!r}, self.{view.Name})\n")
                try:
                    if view.frame.pathname in paths:
                        o.write(f"self.{view.Name}.select({view.frame.name!r})\n")
                except Exception:
                    pass
            
            _save(self.graph)
            _save(self.output)
        
        self.message("\b done.")
