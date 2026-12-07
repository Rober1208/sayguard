# 給其他 hook 用：找一個能用的 Python 3.8 以上，存在 $PY。
# Windows 上的 python3 可能是微軟商店的空殼，所以要真的跑跑看。
PY=
for c in python python3 py; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c "import sys; sys.exit(sys.version_info < (3, 8))" </dev/null >/dev/null 2>&1; then
    PY=$c
    break
  fi
done
[ -n "$PY" ]
