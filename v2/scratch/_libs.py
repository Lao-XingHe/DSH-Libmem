import importlib

for m in ("numpy", "rapidfuzz", "datasketch", "xxhash", "scipy",
          "Levenshtein", "jieba", "sklearn", "mmh3", "regex"):
    try:
        mod = importlib.import_module(m)
        print("%-12s OK   %s" % (m, getattr(mod, "__version__", "?")))
    except Exception as exc:
        print("%-12s MISSING (%s)" % (m, type(exc).__name__))
