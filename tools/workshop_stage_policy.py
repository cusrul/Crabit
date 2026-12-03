def excluded(name):
    lower = name.lower()
    return (
        name.startswith(".")
        or lower in {"__pycache__", "build", "cmakefiles", "cmakecache.txt"}
        or lower.endswith((".pyc", ".pyo", ".local", ".env", ".bak", ".backup", "~"))
    )
