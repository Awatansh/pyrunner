
import os as _os, sys as _sys, atexit as _atexit

_PYRUNNER_OUT = r"/work/images"
_os.environ["PYRUNNER_OUTPUT_DIR"] = _PYRUNNER_OUT
_os.makedirs(_PYRUNNER_OUT, exist_ok=True)

try:
    import matplotlib as _mpl
    _mpl.use("Agg")           # must be set BEFORE importing pyplot
    import matplotlib.pyplot as _plt

    _fig_counter = [0]

    def _save_figure(fig=None):
        _fig_counter[0] += 1
        _path = _os.path.join(_PYRUNNER_OUT, f"figure_{_fig_counter[0]:03d}.png")
        (fig or _plt).savefig(_path, bbox_inches="tight", dpi=150)
        print(f"[PyRunner] figure saved → {_path}", file=_sys.stderr)
        return _path

    # Patch show
    _original_show = _plt.show
    def _patched_show(*a, **kw):
        for fn in _plt.get_fignums():
            _save_figure(_plt.figure(fn))
        _plt.close("all")
    _plt.show = _patched_show

    # Also patch Figure.show on individual figure objects
    try:
        from matplotlib.figure import Figure as _Figure
        _orig_fig_show = _Figure.show
        def _fig_show_patch(self, *a, **kw):
            _save_figure(self)
        _Figure.show = _fig_show_patch
    except Exception:
        pass

    # atexit: grab anything never explicitly shown / saved
    def _atexit_save():
        figs = _plt.get_fignums()
        if figs:
            for fn in figs:
                _save_figure(_plt.figure(fn))
            _plt.close("all")
    _atexit.register(_atexit_save)

except ImportError:
    pass  # matplotlib not installed in this env — that's fine

# ===== USER CODE BEGINS =====
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

print("numpy version:", np.__version__)
print("pandas version:", pd.__version__)

data = {"x": [1,2,3], "y": [4,5,6]}
df = pd.DataFrame(data)
print(df)

plt.figure()
plt.plot([1,2,3], [4,5,6])
plt.title("Test Plot")
plt.show()
