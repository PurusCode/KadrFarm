# Режим object становится умолчанием. Запуск: python apply_object_mode_default.py
from pathlib import Path

path = Path("src/kadr_farm/llm_structured.py")
raw = path.read_bytes()
crlf = b"\r\n" in raw
src = raw.decode("utf-8").replace("\r\n", "\n")

old = '_os.getenv("KADR_LLM_JSON_MODE", "schema")'
new = '_os.getenv("KADR_LLM_JSON_MODE", "object")'

if new in src:
    print("[skip] умолчание уже object")
elif src.count(old) != 1:
    print(f"[fail] якорь найден {src.count(old)} раз. Файл не изменён.")
    raise SystemExit(1)
else:
    src = src.replace(old, new)
    path.write_bytes((src.replace("\n", "\r\n") if crlf else src).encode("utf-8"))
    print("[ok] умолчание переведено на object")

env = Path(".env.example")
text = env.read_text(encoding="utf-8") if env.exists() else ""
if "KADR_LLM_JSON_MODE" not in text:
    env.write_text(text.rstrip() + "\n\n# Режим передачи схемы: object (надёжно), schema (ломается на gemma-test)\nKADR_LLM_JSON_MODE=object\n", encoding="utf-8")
    print("[ok] строка добавлена в .env.example")
else:
    print("[skip] в .env.example строка уже есть")