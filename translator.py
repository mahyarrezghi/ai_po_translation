import polib
import requests
import json
import time
from tqdm import tqdm
import os
import re
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# ============= CONFIG =============
# Read configs from .env
PLUGIN_NAME = os.getenv("PLUGIN_NAME")
INPUT_FILE = os.getenv("INPUT_FILE")
API_URL = os.getenv("API_URL")
API_KEY = os.getenv("API_KEY")
MODEL_NAME = os.getenv("MODEL_NAME")
TARGET_LANG = os.getenv("TARGET_LANG")

# Convert to appropriate types
BATCH_SIZE = int(os.getenv("BATCH_SIZE", 20))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", 5))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", 300))

# Folder name based on plugin name
PLUGIN_FOLDER = re.sub(r'\s+', '-', PLUGIN_NAME.lower())  
os.makedirs(PLUGIN_FOLDER, exist_ok=True)  # Ensure folder exists

# File paths inside plugin folder
OUTPUT_FILE = os.path.join(PLUGIN_FOLDER, f"{os.path.splitext(INPUT_FILE)[0]}-fa_IR.po")
PROGRESS_FILE = os.path.join(PLUGIN_FOLDER, "progress.json")
BATCH_LOG_FILE = os.path.join(PLUGIN_FOLDER, "batch_log.json")
# ===================================

def clean_po_file(input_path):
    """Remove BOM if present, save cleaned file into plugin folder."""
    cleaned_path = os.path.join(
        PLUGIN_FOLDER,
        os.path.basename(input_path).replace(".po", "_clean.po")
    )
    with open(input_path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    with open(cleaned_path, "w", encoding="utf-8") as f:
        f.write(content)
    return cleaned_path

def post_process_lines(lines):
    """Remove accidental msgid/msgstr/comments from LLM output."""
    cleaned = []
    for line in lines:
        line = re.sub(r'^(msgid|msgstr|#\.|#:).*', '', line).strip()
        if line:
            cleaned.append(line)
    return cleaned

def log_batch(batch_index, batch_size, translations_returned, status, time_taken):
    log_entry = {
        "batch_index": batch_index,
        "batch_size": batch_size,
        "translations_returned": translations_returned,
        "status": status,
        "time_taken_sec": round(time_taken, 2)
    }
    if os.path.exists(BATCH_LOG_FILE):
        with open(BATCH_LOG_FILE, "r") as f:
            logs = json.load(f)
    else:
        logs = []
    logs.append(log_entry)
    with open(BATCH_LOG_FILE, "w") as f:
        json.dump(logs, f, indent=2)

def translate_batch(batch, batch_index):
    prompt = (
        f"You are translating WordPress .po file UI strings from English to {TARGET_LANG}.\n"
        f"Do NOT translate or alter the plugin name: \"{PLUGIN_NAME}\".\n"
        "Translations must be natural, fluent, and user-friendly.\n"
        "Preserve placeholders exactly (%s, %d, {var}, etc.).\n"
        "Output ONLY the translations in the same order as provided.\n"
        "No msgid, msgstr, comments, or quotes.\n"
    )
    for e in batch:
        prompt += f"\n{e.msgid}"

    payload = {
        "model": MODEL_NAME,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0
    }

    retries = 0
    status = "ok"
    while retries < MAX_RETRIES:
        try:
            start = time.time()
            response = requests.post(API_URL, headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {API_KEY}"
            }, data=json.dumps(payload), timeout=REQUEST_TIMEOUT)
            elapsed = time.time() - start

            if response.status_code != 200:
                status = f"HTTP_{response.status_code}"
                raise Exception(f"HTTP {response.status_code}: {response.text}")

            data = response.json()
            llm_out = data["choices"][0]["message"]["content"]

            raw_lines = [line.strip() for line in llm_out.split("\n") if line.strip()]
            translations = post_process_lines(raw_lines)

            if len(translations) != len(batch):
                status = "size_mismatch"
                print(f"⚠️ Batch {batch_index}: Expected {len(batch)}, got {len(translations)}.")
                log_batch(batch_index, len(batch), len(translations), status, elapsed)
                return [e.msgstr or "" for e in batch], elapsed

            log_batch(batch_index, len(batch), len(translations), status, elapsed)
            return translations, elapsed

        except Exception as e:
            retries += 1
            wait_time = 2 ** retries
            print(f"⚠️ Batch {batch_index} failed ({e}), retry {retries}/{MAX_RETRIES} after {wait_time}s...")
            time.sleep(wait_time)

    status = "failed"
    log_batch(batch_index, len(batch), 0, status, 0)
    raise Exception(f"❌ Max retries reached - Batch {batch_index} stopped.")

def main():
    if os.path.exists(OUTPUT_FILE):
        print(f"📂 Resuming from existing file: {OUTPUT_FILE}")
        po = polib.pofile(OUTPUT_FILE)
    else:
        cleaned_file = clean_po_file(INPUT_FILE)
        po = polib.pofile(cleaned_file)

    untranslated = [e for e in po if not e.msgstr.strip()]  # Only empty translations
    total_strings = len(untranslated)

    if total_strings == 0:
        print("✅ All strings are already translated.")
        return

    total_batches = (total_strings + BATCH_SIZE - 1) // BATCH_SIZE
    print(f"📦 {total_strings} untranslated strings in {total_batches} batches.")

    total_time = 0
    with tqdm(total=total_strings, unit="string") as pbar:
        for batch_index in range(total_batches):
            batch = untranslated[batch_index * BATCH_SIZE:(batch_index + 1) * BATCH_SIZE]
            translations, elapsed = translate_batch(batch, batch_index)

            for e, t in zip(batch, translations):
                e.msgstr = t

            po.save(OUTPUT_FILE)
            total_time += elapsed
            pbar.update(len(batch))
            pbar.set_postfix({"Batch Time": f"{elapsed:.1f}s"})

    print(f"✅ Done: {OUTPUT_FILE} in {total_time/60:.2f} minutes")

if __name__ == "__main__":
    main()