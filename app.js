/* =========================================================
   File Retype Admin
   - Password gate (default: admin123)
   - Drag/drop or click to upload
   - Extracts text from PDF, images (OCR), DOCX, TXT
   - Saves to localStorage; renders newest cards at bottom
   - Copy / Email (mailto) / Print per entry
========================================================= */

const PASSWORD = "LunchTime";
// Deploy marker — bump when shipping a new build. Visible in the footer so
// you can verify the browser is running the latest code without opening devtools.
const BUILD_ID = "2026-12-07-v26.27.0-nudge-buttons";

// v24: capture EVERYTHING that happens during a build so we can see
// silent failures. Wraps console.log/warn/error and fetch, and keeps
// the last 500 events in memory. The "Show debug log" button on any
// error banner prints them all in a copyable overlay.
window.__jnjDebugLog = [];
function jnjLog(kind, ...args) {
  try {
    const stamp = new Date().toISOString().slice(11, 23);
    const msg = args.map(a => {
      if (a instanceof Error) return `${a.name}: ${a.message}${a.stack ? "\n" + a.stack : ""}`;
      if (typeof a === "object") {
        try { return JSON.stringify(a); } catch { return String(a); }
      }
      return String(a);
    }).join(" ");
    window.__jnjDebugLog.push(`[${stamp}] [${kind}] ${msg}`);
    if (window.__jnjDebugLog.length > 500) window.__jnjDebugLog.shift();
  } catch {}
}
// Mirror console.log/warn/error into the debug log without breaking the console.
["log", "warn", "error", "info"].forEach(k => {
  const orig = console[k].bind(console);
  console[k] = (...args) => { jnjLog(k.toUpperCase(), ...args); orig(...args); };
});
// Catch unhandled promise rejections and top-level errors.
window.addEventListener("error", e => jnjLog("WINDOW-ERROR", e.message, "at", e.filename + ":" + e.lineno));
window.addEventListener("unhandledrejection", e => jnjLog("UNHANDLED", e.reason && e.reason.message || e.reason));
// Wrap fetch to log every request/response so we can see backend calls.
const __origFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const url = typeof args[0] === "string" ? args[0] : (args[0] && args[0].url) || "?";
  const method = (args[1] && args[1].method) || "GET";
  jnjLog("FETCH-REQ", method, url);
  try {
    const resp = await __origFetch(...args);
    jnjLog("FETCH-RESP", method, url, "->", resp.status, resp.statusText);
    return resp;
  } catch (err) {
    jnjLog("FETCH-FAIL", method, url, "->", err.message);
    throw err;
  }
};
jnjLog("BOOT", "v26.27.0 boot. BUILD_ID:", "2026-12-07-v26.27.0-nudge-buttons");
const STORAGE_KEY = "retype_entries_v1";
const AUTH_KEY = "retype_authed_v1";

// Backend endpoint. Uses the same-origin proxy path when deployed via pplx sites,
// otherwise a relative path for local dev.
// Backend endpoint. On Perplexity previews, `__PORT_5000__` gets rewritten to
// a proxy path at deploy time. On Render (or any real host), no rewrite happens,
// so we fall back to a same-origin relative path.
const EXTRACT_URL = "__PORT_5000__".startsWith("__")
  ? "/api/extract-stream"
  : "__PORT_5000__/api/extract-stream";
const CSV_EXPORT_URL = "__PORT_5000__".startsWith("__")
  ? "/api/export-jnj-csv"
  : "__PORT_5000__/api/export-jnj-csv";
const JNJ_BUILD_URL = "__PORT_5000__".startsWith("__")
  ? "/api/jnj-build"
  : "__PORT_5000__/api/jnj-build";
const JNJ_BUILD_SHEET_URL = "__PORT_5000__".startsWith("__")
  ? "/api/jnj-build-sheet"
  : "__PORT_5000__/api/jnj-build-sheet";
const JNJ_MATCH_PHOTOS_URL = "__PORT_5000__".startsWith("__")
  ? "/api/jnj-match-photos"
  : "__PORT_5000__/api/jnj-match-photos";
// v18: AI is back in the photo path — gpt-4o-mini yes/no per photo (~250ms).
// Photos in a batch run concurrently on the server, so what matters is how
// many photos we let hit the API at once. 10 per batch, 3 batches concurrent
// = 30 in flight, well under OpenAI's rate limit and Render's 512MB RAM.
// v26.8: bumped CLIENT concurrency 3 → 6. Real bottleneck on Ashley's
// 378-photo sale was the client only firing 3 batches at once even though
// the server bumped to 8. 6 × 10 = 60 in flight, still safe with Render's
// per-request queue and the retry logic. If a huge sale flakes, drop
// this back to 3 in one line.
// v26.8.1: 6 pinned Render's 1 CPU — even /api/jnj-diag heartbeats
// stopped responding during a 378-photo build. Backing off to 4. Still
// 33% faster than v26.7's 3, but leaves the CPU room to breathe so the
// UI stays alive.
const JNJ_PHOTO_BATCH_SIZE = 10;
const JNJ_PHOTO_CONCURRENCY = 4; // Number of batches to run in parallel.
const JNJ_REMATCH_URL = "__PORT_5000__".startsWith("__")
  ? "/api/jnj-rematch"
  : "__PORT_5000__/api/jnj-rematch";
const JNJ_ZIP_URL = "__PORT_5000__".startsWith("__")
  ? "/api/jnj-zip"
  : "__PORT_5000__/api/jnj-zip";
// v26.18.0: BNB (RainWorx) export. Separate endpoints, J&J export untouched.
const BNB_CHECK_URL = "__PORT_5000__".startsWith("__")
  ? "/api/bnb-check"
  : "__PORT_5000__/api/bnb-check";
const BNB_CARD_URL = "__PORT_5000__".startsWith("__")
  ? "/api/bnb-is-card"
  : "__PORT_5000__/api/bnb-is-card";
const BNB_SPLIT_URL = "__PORT_5000__".startsWith("__")
  ? "/api/bnb-split-gaps"
  : "__PORT_5000__/api/bnb-split-gaps";
const BNB_ZIP_URL = "__PORT_5000__".startsWith("__")
  ? "/api/bnb-zip"
  : "__PORT_5000__/api/bnb-zip";
const BNB_SALES_URL = "__PORT_5000__".startsWith("__")
  ? "/api/bnb-sales"
  : "__PORT_5000__/api/bnb-sales";

// Remember the last-used sale name and seller ID prefix so the user doesn't
// have to retype for every entry in the same session.
const CSV_PREFS_KEY = "retype_csv_prefs_v1";
function loadCsvPrefs() {
  try { return JSON.parse(localStorage.getItem(CSV_PREFS_KEY) || "{}"); }
  catch { return {}; }
}
function saveCsvPrefs(prefs) {
  try { localStorage.setItem(CSV_PREFS_KEY, JSON.stringify(prefs)); } catch {}
}

/* v26.17.24: small-screen block removed. Staff shrink the window to
   copy and paste into their documents. The only notice left is the
   small "Works best on a computer" line on the password page. */

/* -------------------- Text Review Modal (v26 Step 1) --------------------
   After the AI transcribes the sheet(s) but BEFORE we spend time matching
   photos, this modal lets Dave / Kim eyeball every AI-typed row and:
     - Retype any field (item #, lot code, description) in place
     - Merge a wrap-line that was split into two rows into the previous row
     - Split a mashed-together row into two rows
     - Delete a bogus row entirely
   Browser-native spellcheck (spellcheck="true") does the heavy lifting for
   typo detection — SANDLES, FARBERWEAR, KNIFES all get red squiggled by
   the browser, right-click to fix. No custom dictionary yet; browsers
   ignore brand names but those aren't errors anyway.

   Returns a Promise:
     - resolve(newItems[])  when user clicks "Continue to Photos"
     - reject(new Error())  when user clicks "Cancel"

   Items in the returned array have the same shape as items going in
   (item_num, lot_code, description, sheet_seller_num, sheet_index,
    _row_key), so downstream photo-match / CSV code doesn't need to change.
   NOTE: item_num is the LOT NUMBER (e.g. "5435") that Dave prints on his
   tags. lot_code is the LOCATION marker (e.g. "116C") from the right
   column of the sheet. Do NOT swap these — downstream logic depends on
   the distinction. */
function openTextReviewModal(itemsIn) {
  return new Promise((resolve, reject) => {
    // Deep-copy the items so cancel truly restores originals. We only
    // mutate `working` inside the modal.
    const working = itemsIn.map(it => {
      let desc = String(it.description || it.Description || "");
      // v26.17.20: placeholder rows come back with description literally
      // set to "[ADD DESCRIPTION HERE]" when the AI merged/skipped an
      // item. Clear the text so the input renders empty (with a red-ish
      // placeholder hint) instead of Ashley having to select-and-delete.
      if (desc.trim().toUpperCase() === "[ADD DESCRIPTION HERE]") {
        desc = "";
      }
      return {
        _row_key: it._row_key,
        item_num: String(it.item_num || ""),         // LOT # — e.g. "5435"
        lot_code: String(it.lot_code || ""),          // LOCATION — e.g. "116C"
        description: desc,
        sheet_seller_num: it.sheet_seller_num || "",
        sheet_index: it.sheet_index,
        // v26.17.19: server-attached warning for rows the enforcer flagged
        // as uncertain (e.g. # doesn't match sheet at this position).
        warning: it.warning || "",
        // pass through anything else so nothing gets lost
        _original: it,
      };
    });

    // Counter used to mint _row_key values for rows Dave adds via Split.
    // Existing keys look like "row0", "row1"; new ones look like "rowNew1".
    let newRowCounter = 0;

    // ---- Build the overlay DOM ----
    const overlay = document.createElement("div");
    overlay.className = "jnj-review-overlay";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.innerHTML = `
      <div class="jnj-review-modal">
        <div class="jnj-review-head">
          <div>
            <h2>Review typed listings</h2>
            <div class="jnj-review-sub">
              Fix any spellings, wrap-line splits, or wrong lot numbers before we match photos.
              Words underlined in red are possible typos — right-click for suggestions.
            </div>
          </div>
          <div class="jnj-review-actions">
            <button type="button" class="ghost-btn" data-action="cancel">Cancel build</button>
            <button type="button" class="action-btn primary" data-action="continue">Continue to Photos →</button>
          </div>
        </div>
        <div class="jnj-review-hint">
          <strong>Row tools:</strong>
          <span class="jnj-review-hint-item"><span class="tool-swatch merge">↑</span> Merge into row above</span>
          <span class="jnj-review-hint-item"><span class="tool-swatch split">↲</span> Split into two rows</span>
          <span class="jnj-review-hint-item"><span class="tool-swatch delete">×</span> Delete row</span>
          <span class="jnj-review-hint-item" style="color:#0f766e;">✎ Misspelled words show a red underline in Description</span>
          <span class="jnj-review-count" data-role="count"></span>
        </div>
        <div class="jnj-warn-banner" data-role="warn-banner" style="display:none;"></div>
        <div class="jnj-review-body">
          <table class="jnj-review-table">
            <thead>
              <tr>
                <th style="width:44px;">#</th>
                <th style="width:96px;">Lot #</th>
                <th style="width:80px;">Location</th>
                <th style="width:96px;">Seller</th>
                <th>Description</th>
                <th style="width:130px;">Tools</th>
              </tr>
            </thead>
            <tbody data-role="rows"></tbody>
          </table>
        </div>
        <div class="jnj-review-foot">
          <div class="jnj-review-foot-msg">
            Done reviewing? Click <strong>Continue to Photos</strong> to match photos to these lots.
          </div>
          <div class="jnj-review-actions">
            <button type="button" class="ghost-btn" data-action="cancel">Cancel build</button>
            <button type="button" class="action-btn primary" data-action="continue">Continue to Photos →</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    document.body.style.overflow = "hidden";

    const rowsEl = overlay.querySelector('[data-role="rows"]');
    const countEl = overlay.querySelector('[data-role="count"]');

    // ---- Render all rows ----
    // v26.5: insert a sheet-header row before each sheet's first row.
    // The header shows "Sheet N — Seller: [__input__] Apply to all" so Ashley
    // can type the boxed seller # ONCE per sheet and stamp every row on that
    // sheet in a single click.
    function renderRows() {
      rowsEl.innerHTML = "";
      let lastSheetIdx = null;
      working.forEach((row, idx) => {
        // Insert sheet-header row when sheet_index changes.
        const curSheet = (row.sheet_index !== undefined && row.sheet_index !== null) ? row.sheet_index : 0;
        if (curSheet !== lastSheetIdx) {
          lastSheetIdx = curSheet;
          // Find current seller across this sheet (first non-blank wins as the display default).
          const sameSheetRows = working.filter(r => (r.sheet_index === row.sheet_index));
          const firstSeller = (sameSheetRows.find(r => (r.sheet_seller_num || "").toString().trim()) || {}).sheet_seller_num || "";
          const headerTr = document.createElement("tr");
          headerTr.className = "jnj-review-sheet-header";
          headerTr.innerHTML = `
            <td colspan="6" style="background:#f1f5f9; border-top:2px solid #94a3b8; padding:8px 10px;">
              <strong style="color:#0f172a;">Sheet ${curSheet + 1}</strong>
              <span style="margin-left:12px; color:#475569;">Seller (boxed number at top):</span>
              <input type="text" data-role="sheet-seller-input" data-sheet-idx="${curSheet}" value="${_escAttr(firstSeller)}" placeholder="e.g. 456" style="margin-left:6px; padding:4px 8px; border:1px solid #cbd5e1; border-radius:6px; width:110px; font-family:ui-monospace, Menlo, monospace; font-size:13px;" />
              <button type="button" data-role="sheet-seller-apply" data-sheet-idx="${curSheet}" style="margin-left:6px; padding:4px 10px; border:1px solid #0f766e; background:#0f766e; color:#fff; border-radius:6px; font-size:12px; cursor:pointer;">Apply to all rows on this sheet</button>
              <span style="margin-left:12px; color:#64748b; font-size:12px;">${sameSheetRows.length} row${sameSheetRows.length === 1 ? "" : "s"}</span>
            </td>`;
          rowsEl.appendChild(headerTr);
        }
        const tr = document.createElement("tr");
        tr.dataset.rowKey = row._row_key;
        // v26.17.19: highlight uncertain rows with a yellow left border
        // and a small ⚠ indicator in the # cell.
        if (row.warning) {
          tr.classList.add("jnj-warn");
          tr.title = row.warning;
        }
        // Item # cell — editable, monospace, small.
        const numTd = document.createElement("td");
        numTd.className = "idx";
        if (row.warning) {
          numTd.innerHTML = `<span class="jnj-warn-icon" title="${_escAttr(row.warning)}">⚠</span> ${String(idx + 1)}`;
        } else {
          numTd.textContent = String(idx + 1);
        }
        tr.appendChild(numTd);

        const itemTd = document.createElement("td");
        itemTd.innerHTML = `<input type="text" class="jnj-review-input item" value="${_escAttr(row.item_num)}" spellcheck="false" placeholder="Lot #" />`;
        tr.appendChild(itemTd);

        const lotTd = document.createElement("td");
        lotTd.innerHTML = `<input type="text" class="jnj-review-input lot" value="${_escAttr(row.lot_code)}" spellcheck="false" placeholder="—" />`;
        tr.appendChild(lotTd);

        // Seller cell — the boxed number at top of sheet. Editable in case
        // AI missed it. Auto-fills from the sheet group so Ashley rarely has
        // to touch it, but if a whole sheet is blank she can type it in one
        // row and use "Copy seller ↓" to fill the rest of the sheet.
        const sellerTd = document.createElement("td");
        sellerTd.innerHTML = `<input type="text" class="jnj-review-input seller" value="${_escAttr(row.sheet_seller_num)}" spellcheck="false" placeholder="Seller" title="Boxed seller # from top of sheet" />`;
        tr.appendChild(sellerTd);

        // Description — textarea so long descriptions grow, spellcheck=true.
        // v26.3: added lang="en" + autocorrect/autocapitalize hints so Safari
        // and Chrome actually engage the browser spell dictionary. Without
        // an explicit lang, some browsers skip spellchecking in overlays.
        const descTd = document.createElement("td");
        // v26.17.20: on flagged rows with empty description (placeholder),
        // show a red-ish placeholder hint so Ashley knows to type here.
        const descPlaceholder = (row.warning && !row.description) ? "← type description from sheet" : "";
        descTd.innerHTML = `<textarea class="jnj-review-input desc" spellcheck="true" lang="en" autocorrect="on" autocapitalize="sentences" rows="1" placeholder="${_escAttr(descPlaceholder)}">${_escText(row.description)}</textarea>`;
        tr.appendChild(descTd);

        // Tools cell — Merge ↑, Split ↲, Delete ×.
        const tools = document.createElement("td");
        tools.className = "tools";
        tools.innerHTML = `
          <button type="button" class="row-tool merge" title="Merge this row's text into the row above" data-action="merge">↑</button>
          <button type="button" class="row-tool split" title="Split into two rows (adds a blank row below)" data-action="split">↲</button>
          <button type="button" class="row-tool delete" title="Delete this row" data-action="delete">×</button>
        `;
        tr.appendChild(tools);

        // Wire input changes back into working[]
        const itemInput = tr.querySelector(".jnj-review-input.item");
        const lotInput = tr.querySelector(".jnj-review-input.lot");
        const descInput = tr.querySelector(".jnj-review-input.desc");
        // Autosize textarea to content height
        const autosize = (ta) => {
          ta.style.height = "auto";
          ta.style.height = (ta.scrollHeight + 2) + "px";
        };
        const sellerInput = sellerTd.querySelector("input");
        itemInput.addEventListener("input", () => {
          row.item_num = itemInput.value;
          // v26.17.19: once Ashley edits the # on a flagged row, clear the
          // warning and re-render so the yellow highlight disappears.
          if (row.warning) {
            row.warning = "";
            renderRows();
          }
        });
        lotInput.addEventListener("input", () => { row.lot_code = lotInput.value; });
        sellerInput.addEventListener("input", () => { row.sheet_seller_num = sellerInput.value; });
        descInput.addEventListener("input", () => {
          row.description = descInput.value;
          autosize(descInput);
        });
        // Row-tool button handlers
        tools.addEventListener("click", (e) => {
          const btn = e.target.closest("button.row-tool");
          if (!btn) return;
          const action = btn.dataset.action;
          if (action === "merge") {
            // Merge this row into the row above. Concatenate description with
            // a single space. Preserve the row-above's item_num and lot.
            if (idx === 0) {
              toast("Can't merge — this is the first row.");
              return;
            }
            const above = working[idx - 1];
            const merged = (above.description || "").trim() + " " + (row.description || "").trim();
            above.description = merged.replace(/\s+/g, " ").trim();
            working.splice(idx, 1);
            renderRows();
          } else if (action === "split") {
            // Insert a blank row directly below this one. Cursor jumps to
            // the new row's description field.
            // v26.17.4: new row starts COMPLETELY BLANK — no inheritance.
            // Ashley wants row edits to stand alone. Sheet-index is the only
            // structural field we carry over (so the new row belongs to the
            // same sheet visually and for CSV grouping).
            newRowCounter += 1;
            const newRow = {
              _row_key: `rowNew${newRowCounter}`,
              item_num: "",
              lot_code: "",
              description: "",
              sheet_seller_num: "",
              sheet_index: row.sheet_index,
              _original: null,   // brand-new, no original
            };
            working.splice(idx + 1, 0, newRow);
            renderRows();
            // Focus the new row's description after render
            const nextTr = rowsEl.querySelector(`tr[data-row-key="${newRow._row_key}"]`);
            const nextDesc = nextTr && nextTr.querySelector("textarea.desc");
            if (nextDesc) nextDesc.focus();
          } else if (action === "delete") {
            if (!confirm(`Delete row ${idx + 1} (item ${row.item_num || "[blank]"})?\n\nThis cannot be undone within the review.`)) return;
            working.splice(idx, 1);
            renderRows();
          }
        });

        rowsEl.appendChild(tr);
        // Autosize the description after mount
        autosize(descInput);
      });
      countEl.textContent = `${working.length} lot${working.length === 1 ? "" : "s"}`;
      // v26.17.19: warn banner for rows the enforcer flagged as uncertain.
      const warnBanner = overlay.querySelector('[data-role="warn-banner"]');
      const warnRows = working.filter(r => r.warning);
      if (warnRows.length > 0 && warnBanner) {
        const nums = warnRows.map(r => r.item_num || "[blank]").join(", ");
        warnBanner.innerHTML = `<strong>⚠ ${warnRows.length} row${warnRows.length === 1 ? "" : "s"} need your attention.</strong> ` +
          `The sheet's lot numbers didn't match what the AI typed on: <strong>${_escText(nums)}</strong>. ` +
          `Rows are highlighted in yellow below — hover the ⚠ for details. ` +
          `Use the row tools (↑ merge, ↲ split, × delete) to fix.`;
        warnBanner.style.display = "";
      } else if (warnBanner) {
        warnBanner.style.display = "none";
      }
    }
    renderRows();

    // ---- Wire header / footer buttons ----
    function cleanup() {
      document.body.style.overflow = "";
      try { overlay.remove(); } catch {}
    }
    // v26.5: Apply-to-sheet handler for the Seller field in sheet header rows.
    // Reads the header's <input>, stamps sheet_seller_num onto every working
    // row with matching sheet_index, then re-renders so per-row inputs update.
    overlay.addEventListener("click", (e) => {
      const applyBtn = e.target.closest('button[data-role="sheet-seller-apply"]');
      if (!applyBtn) return;
      const sheetIdx = parseInt(applyBtn.dataset.sheetIdx, 10);
      const input = overlay.querySelector(`input[data-role="sheet-seller-input"][data-sheet-idx="${sheetIdx}"]`);
      const val = (input.value || "").toString().trim().toUpperCase().replace(/\s+/g, "");
      let stamped = 0;
      for (const r of working) {
        if (r.sheet_index === sheetIdx) {
          r.sheet_seller_num = val;
          stamped += 1;
        }
      }
      renderRows();
      toast(`Stamped seller "${val || "(blank)"}" onto ${stamped} row${stamped === 1 ? "" : "s"} on sheet ${sheetIdx + 1}.`);
    });
    overlay.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      if (action === "cancel") {
        if (!confirm("Cancel this build?\n\nThe AI-typed listings will be discarded. You can start over anytime.")) return;
        cleanup();
        reject(new Error("cancelled"));
      } else if (action === "continue") {
        // Strip empty rows silently (a row with no item#, no lot, no desc
        // is junk and would break the CSV downstream).
        const kept = working.filter(r =>
          (r.item_num || "").trim() ||
          (r.lot_code || "").trim() ||
          (r.description || "").trim()
        );
        if (!kept.length) {
          alert("Every row is empty. Please add at least one item, or Cancel.");
          return;
        }
        // Rebuild items in the exact shape downstream expects.
        const out = kept.map(r => {
          const base = r._original ? { ...r._original } : {};
          base.item_num = (r.item_num || "").trim().toUpperCase().replace(/\s+/g, "");
          base.lot_code = (r.lot_code || "").trim().toUpperCase().replace(/\s+/g, "");
          base.description = (r.description || "").trim();
          base.Description = base.description; // alias for any legacy readers
          // Sanitize seller to digits/letters only (AA prefix is added downstream).
          base.sheet_seller_num = (r.sheet_seller_num || "").toString().trim().toUpperCase().replace(/\s+/g, "");
          base.sheet_index = r.sheet_index;
          base._row_key = r._row_key;
          return base;
        });
        cleanup();
        resolve(out);
      }
    });

    // Escape key = cancel
    const escHandler = (e) => {
      if (e.key === "Escape") {
        if (confirm("Cancel this build?\n\nThe AI-typed listings will be discarded.")) {
          document.removeEventListener("keydown", escHandler);
          cleanup();
          reject(new Error("cancelled"));
        }
      }
    };
    document.addEventListener("keydown", escHandler);
  });
}
function _escAttr(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function _escText(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/* -------------------- DOM refs -------------------- */
const lockScreen = document.getElementById("lockScreen");
const lockForm = document.getElementById("lockForm");
const passwordInput = document.getElementById("passwordInput");
const lockError = document.getElementById("lockError");
const app = document.getElementById("app");

const dropZone = document.getElementById("dropZone");
const fileInput = document.getElementById("fileInput");
const processingTray = document.getElementById("processingTray");
const processingList = document.getElementById("processingList");

const entriesGrid = document.getElementById("entriesGrid");
const emptyState = document.getElementById("emptyState");
const entryCount = document.getElementById("entryCount");

const lockBtn = document.getElementById("lockBtn");
const clearAllBtn = document.getElementById("clearAllBtn");
const toastEl = document.getElementById("toast");

/* -------------------- Storage helpers -------------------- */
function loadEntries() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
  } catch { return []; }
}
function saveEntries(entries) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(entries));
  } catch (e) {
    toast("Storage full — can't save more entries", "error");
  }
}
function addEntry(entry) {
  const entries = loadEntries();
  entries.push(entry);
  saveEntries(entries);
  return entries;
}
function updateEntryText(id, newText) {
  const entries = loadEntries();
  const idx = entries.findIndex(e => e.id === id);
  if (idx >= 0) {
    entries[idx].text = newText;
    saveEntries(entries);
  }
}
function deleteEntry(id) {
  const entries = loadEntries().filter(e => e.id !== id);
  saveEntries(entries);
  render();
}

/* -------------------- Auth -------------------- */
// Always require password on fresh page loads. No persistent auth.
function tryAuth() {
  // no-op: user must enter password every time the page loads
}
function unlock() {
  lockScreen.classList.add("hidden");
  app.classList.remove("hidden");
  render();
}
function lock() {
  app.classList.add("hidden");
  lockScreen.classList.remove("hidden");
  passwordInput.value = "";
  passwordInput.focus();
}

lockForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (passwordInput.value === PASSWORD) {
    lockError.textContent = "";
    unlock();
  } else {
    lockError.textContent = "Incorrect password";
    passwordInput.select();
  }
});

lockBtn.addEventListener("click", lock);

let clearConfirming = false;
clearAllBtn.addEventListener("click", () => {
  if (loadEntries().length === 0) { toast("Nothing to clear"); return; }
  if (clearConfirming) {
    saveEntries([]);
    render();
    toast("All entries cleared");
    clearAllBtn.textContent = "Clear all";
    clearConfirming = false;
    return;
  }
  clearConfirming = true;
  clearAllBtn.textContent = "Click again to confirm";
  setTimeout(() => {
    clearConfirming = false;
    clearAllBtn.textContent = "Clear all";
  }, 2500);
});

/* -------------------- File handling -------------------- */
dropZone.addEventListener("click", () => fileInput.click());
dropZone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
});
fileInput.addEventListener("change", (e) => {
  handleFiles(Array.from(e.target.files));
  fileInput.value = "";
});

["dragenter", "dragover"].forEach(ev =>
  dropZone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    dropZone.classList.add("drag-over");
  })
);
["dragleave", "drop"].forEach(ev =>
  dropZone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    dropZone.classList.remove("drag-over");
  })
);
dropZone.addEventListener("drop", (e) => {
  const files = Array.from(e.dataTransfer.files || []);
  if (files.length) handleFiles(files);
});

async function handleFiles(files) {
  if (!files.length) return;
  processingTray.classList.remove("hidden");
  const items = files.map(file => {
    const li = document.createElement("li");
    li.innerHTML = `
      <span class="spinner"></span>
      <span class="name"></span>
      <span class="status">preparing…</span>`;
    li.querySelector(".name").textContent = file.name;
    processingList.appendChild(li);
    return { file, li };
  });

  // Process files sequentially at the file level, but each file's pages run in parallel on the server.
  for (const { file, li } of items) {
    const statusEl = li.querySelector(".status");
    try {
      const text = await extractTextStream(file, (msg) => { statusEl.textContent = msg; });
      const entry = {
        id: crypto.randomUUID ? crypto.randomUUID() : String(Date.now() + Math.random()),
        name: file.name,
        type: file.type || guessType(file.name),
        size: file.size,
        text: text.trim() || "(no text found in this file)",
        createdAt: new Date().toISOString(),
      };
      addEntry(entry);
      li.classList.add("done");
      li.querySelector(".spinner").outerHTML =
        `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="color: var(--success); flex-shrink:0;"><polyline points="20 6 9 17 4 12"/></svg>`;
      statusEl.textContent = "done";
    } catch (err) {
      console.error(err);
      li.classList.add("error");
      li.querySelector(".spinner").outerHTML =
        `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="color: var(--danger); flex-shrink:0;"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;
      statusEl.textContent = err.message || "failed";
    }
    render();
  }

  // Auto-hide tray after a moment (all items finished)
  setTimeout(() => {
    processingList.innerHTML = "";
    processingTray.classList.add("hidden");
  }, 4500);
}

function guessType(name) {
  const ext = name.split(".").pop().toLowerCase();
  const map = {
    pdf: "application/pdf",
    docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    doc: "application/msword",
    txt: "text/plain",
    png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
    gif: "image/gif", bmp: "image/bmp", webp: "image/webp",
  };
  return map[ext] || "";
}

/* -------------------- Text extractor (streaming backend OCR) -------------------- */
async function extractTextStream(file, onProgress) {
  const fd = new FormData();
  fd.append("file", file);

  let res;
  try {
    res = await fetch(EXTRACT_URL, { method: "POST", body: fd });
  } catch (e) {
    throw new Error("network error");
  }
  if (!res.ok || !res.body) {
    throw new Error(`server error (${res.status})`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalText = "";
  let totalPages = 0;
  let totalNonBlank = 0;
  let blankCount = 0;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let idx;
    while ((idx = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, idx).trim();
      buffer = buffer.slice(idx + 1);
      if (!line) continue;
      let evt;
      try { evt = JSON.parse(line); } catch { continue; }

      if (evt.type === "start") {
        totalPages = evt.pages;
        onProgress(totalPages > 1 ? `checking ${totalPages} pages…` : "reading…");
      } else if (evt.type === "skip") {
        blankCount++;
      } else if (evt.type === "done_page") {
        totalNonBlank = evt.total_nonblank;
        const skipMsg = blankCount ? ` (${blankCount} blank skipped)` : "";
        onProgress(`page ${evt.completed} of ${totalNonBlank} done${skipMsg}`);
      } else if (evt.type === "final") {
        finalText = evt.text || "";
      } else if (evt.type === "error") {
        throw new Error(evt.message || "extraction failed");
      }
    }
  }
  return finalText;
}

/* -------------------- Rendering -------------------- */
function render() {
  const entries = loadEntries();
  entryCount.textContent = entries.length;
  entriesGrid.innerHTML = "";
  if (entries.length === 0) {
    emptyState.classList.remove("hidden");
    return;
  }
  emptyState.classList.add("hidden");
  // Newest at the bottom (as requested — "boxes appear at the bottom of recent ones")
  entries.forEach(entry => entriesGrid.appendChild(entryCard(entry)));
}

/* -------------------- Auction item parsing -------------------- */
// Backend now outputs ONLY item lines. Each line = one auction item that
// starts with the item number then the description.
function parseAuctionItems(text) {
  if (!text) return { header: "", items: [] };
  const items = [];
  const ITEM_RE = /^[A-Z0-9]*\d{3,}[A-Z0-9]*\s/;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    if (/^---\s*Page/i.test(line)) continue;
    if (ITEM_RE.test(line)) {
      items.push({ description: line });
    } else if (items.length) {
      // Continuation of the previous item's description
      items[items.length - 1].description += " " + line;
    }
    // If it doesn't match and there's no previous item yet, silently drop it
  }
  return { header: "", items };
}

function auctionItemHtml(item, idx) {
  const description = escapeHtml(item.description || "");
  const descAttr = (item.description || "").replace(/"/g, "&quot;");
  // Pull the leading item number for the pill on the left.
  const numMatch = (item.description || "").match(/^([A-Z0-9]+)\b/);
  const numLabel = numMatch ? numMatch[1] : `#${idx+1}`;
  return `
    <div class="auction-item">
      <div class="ai-num">${escapeHtml(numLabel)}</div>
      <div class="ai-fields">
        <div class="ai-field">
          <div class="ai-label">
            <span>DESCRIPTION</span>
            <button class="field-copy" data-copy="${descAttr}" title="Copy description" type="button">Copy</button>
          </div>
          <div class="ai-value ai-desc">${description || '<em>(empty)</em>'}</div>
        </div>
      </div>
    </div>
  `;
}

function entryCard(entry) {
  const card = document.createElement("article");
  card.className = "entry-card";
  card.dataset.id = entry.id;

  const iconSvg = fileIconSvg(entry.type, entry.name);
  const date = formatDate(entry.createdAt);

  const parsed = parseAuctionItems(entry.text);
  const itemsHtml = parsed.items.length
    ? parsed.items.map((it, idx) => auctionItemHtml(it, idx)).join("")
    : `<div class="auction-empty">No item rows detected. Raw text below.</div>`;
  const headerHtml = parsed.header ? `<div class="auction-header">${escapeHtml(parsed.header)}</div>` : "";

  card.innerHTML = `
    <div class="entry-head">
      <div class="entry-icon">${iconSvg}</div>
      <div class="entry-meta">
        <div class="entry-name" title="${escapeHtml(entry.name)}">${escapeHtml(entry.name)}</div>
        <div class="entry-date">${date} · ${parsed.items.length} item${parsed.items.length===1?"":"s"}</div>
      </div>
      <button class="entry-delete" title="Delete entry" aria-label="Delete entry">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <polyline points="3 6 5 6 21 6"/>
          <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>
          <path d="M10 11v6M14 11v6"/>
          <path d="M9 6V4a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2"/>
        </svg>
      </button>
    </div>
    <div class="entry-body">
      ${headerHtml}
      <div class="auction-items">${itemsHtml}</div>
      <details class="raw-toggle">
        <summary>Show raw text (one item per line)</summary>
        <textarea class="entry-text" spellcheck="false"></textarea>
      </details>
    </div>
    <div class="entry-actions">
      <button class="action-btn primary" data-act="copy">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
        Copy
      </button>
      <button class="action-btn" data-act="csv">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/></svg>
        JnJ CSV
      </button>
      <button class="action-btn" data-act="email">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>
        Email
      </button>
      <button class="action-btn" data-act="print">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
        Print
      </button>
      <button class="action-btn danger" data-act="delete">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2"/></svg>
        Delete
      </button>
    </div>
  `;

  // Wire up
  const textarea = card.querySelector(".entry-text");
  textarea.value = entry.text;
  textarea.addEventListener("input", () => {
    updateEntryText(entry.id, textarea.value);
  });

  // Per-field copy buttons on each auction item
  card.querySelectorAll(".field-copy").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      const val = btn.getAttribute("data-copy") || "";
      copyText(val);
    });
  });

  // Small trash icon in header — no confirm, immediate delete (works even in iframes)
  card.querySelector(".entry-delete").addEventListener("click", () => {
    deleteEntry(entry.id);
    toast("Entry deleted");
  });

  card.querySelectorAll(".action-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const act = btn.dataset.act;
      const text = textarea.value;
      if (act === "copy") copyText(text);
      else if (act === "csv") downloadJnjCsv(text, entry.name);
      else if (act === "email") emailText(entry.name, text);
      else if (act === "print") printCard(card);
      else if (act === "delete") {
        // Delete with a lightweight inline confirm using button state
        if (btn.dataset.confirming === "1") {
          deleteEntry(entry.id);
          toast("Entry deleted");
        } else {
          btn.dataset.confirming = "1";
          const original = btn.innerHTML;
          btn.innerHTML = "Click again to confirm";
          setTimeout(() => {
            btn.dataset.confirming = "";
            btn.innerHTML = original;
          }, 2500);
        }
      }
    });
  });

  return card;
}

function fileIconSvg(type, name) {
  const n = (name || "").toLowerCase();
  if ((type || "").startsWith("image/") || /\.(png|jpe?g|gif|bmp|webp)$/.test(n)) {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>`;
  }
  if ((type || "").includes("pdf") || n.endsWith(".pdf")) {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;
  }
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="15" y2="17"/></svg>`;
}

/* -------------------- Actions -------------------- */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Copied to clipboard");
  } catch {
    // Fallback
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
    toast("Copied to clipboard");
  }
}

function emailText(name, text) {
  const subject = encodeURIComponent(`Retyped: ${name}`);
  // mailto has practical length limits — cap body at ~1800 chars
  const capped = text.length > 1800
    ? text.slice(0, 1800) + "\n\n[…truncated — copy full text from the workspace]"
    : text;
  const body = encodeURIComponent(capped);
  window.location.href = `mailto:?subject=${subject}&body=${body}`;
}

async function downloadJnjCsv(transcript, sourceName) {
  const prefs = loadCsvPrefs();
  const dialog = showCsvDialog(prefs);
  const result = await dialog.result;
  if (!result) return; // user cancelled

  const { saleName, sellerId, sellerStart } = result;
  saveCsvPrefs({ saleName, sellerId, sellerStart });

  const fd = new FormData();
  fd.append("transcript", transcript);
  fd.append("sale_name", saleName);
  fd.append("seller_id", sellerId);
  fd.append("seller_start", String(sellerStart));

  let res;
  try {
    res = await fetch(CSV_EXPORT_URL, { method: "POST", body: fd });
  } catch (e) {
    toast("Network error — could not build CSV");
    return;
  }
  if (!res.ok) {
    let msg = `CSV export failed (${res.status})`;
    try { const j = await res.json(); if (j.detail) msg = j.detail; } catch {}
    toast(msg);
    return;
  }

  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  // Try to extract filename from Content-Disposition header
  const disp = res.headers.get("content-disposition") || "";
  const m = disp.match(/filename="([^"]+)"/);
  a.download = m ? m[1] : `jnj-export.csv`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }, 100);
  toast("CSV downloaded");
}

function showCsvDialog(prefs) {
  // Build a modal dialog for sale name + seller ID input
  const backdrop = document.createElement("div");
  backdrop.className = "csv-dialog-backdrop";
  backdrop.innerHTML = `
    <div class="csv-dialog">
      <h3>Download JnJ CSV</h3>
      <p class="csv-dialog-sub">Fill these in to build the JnJ import file. Values are remembered for next time.</p>
      <label class="csv-field">
        <span>Sale name</span>
        <input type="text" id="csvSaleName" placeholder="e.g. APRIL 16 ~ Q SALE" value="${escapeAttr(prefs.saleName || '')}" />
        <small>Goes in the Category column of the CSV</small>
      </label>
      <label class="csv-field">
        <span>Seller ID prefix</span>
        <input type="text" id="csvSellerId" placeholder="e.g. AA" value="${escapeAttr(prefs.sellerId || 'AA')}" />
        <small>Combined with the starting number to make cf_SellerID (e.g. AA1961)</small>
      </label>
      <label class="csv-field">
        <span>Starting number</span>
        <input type="number" id="csvSellerStart" min="0" step="1" value="${escapeAttr(prefs.sellerStart || 1000)}" />
        <small>First row gets this number, then it counts up (1000, 1001, 1002...)</small>
      </label>
      <div class="csv-dialog-actions">
        <button type="button" class="action-btn" id="csvCancel">Cancel</button>
        <button type="button" class="action-btn primary" id="csvOk">Download CSV</button>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const saleInput = backdrop.querySelector("#csvSaleName");
  const sellerInput = backdrop.querySelector("#csvSellerId");
  const startInput = backdrop.querySelector("#csvSellerStart");
  setTimeout(() => saleInput.focus(), 30);

  const result = new Promise((resolve) => {
    const cleanup = () => backdrop.remove();
    backdrop.querySelector("#csvCancel").addEventListener("click", () => {
      cleanup(); resolve(null);
    });
    backdrop.querySelector("#csvOk").addEventListener("click", () => {
      const saleName = saleInput.value.trim();
      const sellerId = sellerInput.value.trim().toUpperCase();
      const sellerStart = parseInt(startInput.value, 10) || 1000;
      cleanup();
      resolve({ saleName, sellerId, sellerStart });
    });
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) { cleanup(); resolve(null); }
    });
    backdrop.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { cleanup(); resolve(null); }
      else if (e.key === "Enter" && e.target.tagName === "INPUT") {
        backdrop.querySelector("#csvOk").click();
      }
    });
  });

  return { result };
}

function escapeAttr(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function printCard(card) {
  card.classList.add("print-target");
  // Sync textarea value into DOM for print (textarea .value doesn't print reliably)
  const ta = card.querySelector(".entry-text");
  const origRows = ta.getAttribute("rows");
  ta.setAttribute("rows", Math.max(6, ta.value.split("\n").length + 2));
  window.print();
  setTimeout(() => {
    card.classList.remove("print-target");
    if (origRows) ta.setAttribute("rows", origRows);
    else ta.removeAttribute("rows");
  }, 500);
}

/* -------------------- Utilities -------------------- */
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}
function formatDate(iso) {
  const d = new Date(iso);
  const opts = { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" };
  return d.toLocaleString(undefined, opts);
}
let toastTimer;
function toast(msg) {
  toastEl.textContent = msg;
  toastEl.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2000);
}

/* =========================================================
   JnJ Sale Builder
   - Second dropzone that takes a sheet + photos together
   - Sends everything to /api/jnj-build
   - Renders a preview with per-item photo assignments
   - User can retry AI match, drag photos between items,
     or drop a photo back onto the "unmatched" pool
   - Download button POSTs to /api/jnj-zip → downloads zip
========================================================= */

const jnjDropZone = document.getElementById("jnjDropZone");
const jnjFileInput = document.getElementById("jnjFileInput");
const jnjPreview = document.getElementById("jnjPreview");
const jnjItemsList = document.getElementById("jnjItemsList");
const jnjUnmatched = document.getElementById("jnjUnmatched");
const jnjSaleName = document.getElementById("jnjSaleName");
const jnjSellerId = document.getElementById("jnjSellerId");
const jnjSellerStart = document.getElementById("jnjSellerStart");
const jnjPreviewSub = document.getElementById("jnjPreviewSub");
const jnjDownloadBtn = document.getElementById("jnjDownloadBtn");
const jnjCancelBtn = document.getElementById("jnjCancelBtn");

// State: current build session in memory
let jnjState = null;
// Shape:
//   items: [{item_num, lot_code, description}]
//   photos: Map<filename, {file: File, thumb: string, tag_read, description_read, item_num_match, match_kind}>
//   itemPhotos: { item_num: [filename, ...] }  // ordered
//   unmatched: [filename, ...]

function jnjResetState() {
  // v25.57: release object URLs so the browser can free the underlying photo
  // blobs. Previously a "clear data" wipe left thumbnail URLs pointing at
  // File objects, and if the next build didn't fully re-populate them, the
  // preview could render the previous sale's photos next to new items.
  try {
    if (jnjState && jnjState.photos && typeof jnjState.photos.forEach === "function") {
      jnjState.photos.forEach(p => {
        if (p && p.thumb && typeof p.thumb === "string" && p.thumb.startsWith("blob:")) {
          try { URL.revokeObjectURL(p.thumb); } catch {}
        }
      });
    }
  } catch {}
  jnjState = null;
  jnjPreview.classList.add("hidden");
  jnjItemsList.innerHTML = "";
  jnjUnmatched.innerHTML = "<em>none</em>";
}

function jnjRestorePrefs() {
  const prefs = loadCsvPrefs();
  if (prefs.sale_name) jnjSaleName.value = prefs.sale_name;
  if (prefs.seller_id) jnjSellerId.value = prefs.seller_id;
  if (prefs.seller_start) jnjSellerStart.value = prefs.seller_start;
  if (dncSite) dncSite.value = "bnb";   // v26.19.0: BNB only
  bnbApplySite();
}

function jnjSavePrefs() {
  saveCsvPrefs({
    sale_name: jnjSaleName.value.trim(),
    seller_id: jnjSellerId.value.trim(),
    seller_start: jnjSellerStart.value.trim() || "1000",
    site: dncSite ? dncSite.value : "jnj",
  });
}

/* ---- v26.18.0: BNB MODE ----
   Same reading + review screen. Only the export at the end is different.
   Pick "BNB (RainWorx)" in the Website box and the Download ZIP button
   builds a RainWorx import file instead of the J&J file. */
const dncSite = document.getElementById("dncSite");
const bnbCategory = document.getElementById("bnbCategory");
const bnbStart = document.getElementById("bnbStart");
const bnbEnd = document.getElementById("bnbEnd");
const jnjPreviewTitle = document.getElementById("jnjPreviewTitle");
const jnjSellerStartWrap = document.getElementById("jnjSellerStartWrap");
let bnbSalesList = null;      // cached list from /api/bnb-sales
let bnbSalesLoading = null;

function bnbIsOn() { return true; }   // v26.19.0: J&J removed, always BNB

function bnbNormSale(name) {
  return String(name || "").toUpperCase()
    .replace(/\s*~\s*/g, " ~ ")
    .replace(/\s+/g, " ")
    .trim();
}
// "NOVEMBER 19 ~ CC SALE" -> "NOVEMBER 19|CC" so small typing differences still match.
function bnbSaleKey(name) {
  const n = bnbNormSale(name);
  const m = n.match(/([A-Z]+)\.?\s+(\d{1,2})\D*?~\s*([A-Z]{1,3})\b/);
  if (!m) return n;
  return m[1].slice(0, 3) + " " + parseInt(m[2], 10) + "|" + m[3];
}

function bnbSetAuto(input, value) {
  if (!input || !value) return;
  if (input.value.trim() === "" || input.dataset.auto === "1") {
    input.value = value;
    input.dataset.auto = "1";
  }
}
[bnbCategory, bnbStart, bnbEnd].forEach((el) => {
  if (el) el.addEventListener("input", () => { delete el.dataset.auto; });
});

async function bnbLoadSales() {
  if (bnbSalesList) return bnbSalesList;
  if (bnbSalesLoading) return bnbSalesLoading;
  bnbSalesLoading = (async () => {
    try {
      const res = await fetch(BNB_SALES_URL);
      const j = await res.json();
      bnbSalesList = Array.isArray(j.sales) ? j.sales : [];
    } catch (e) {
      jnjLog("BNB", "could not load BNB sales list:", e && e.message);
      bnbSalesList = [];
    }
    bnbSalesLoading = null;
    return bnbSalesList;
  })();
  return bnbSalesLoading;
}

async function bnbFillFromSale() {
  if (!bnbIsOn()) return;
  const name = jnjSaleName.value.trim();
  if (!name) return;
  const sales = await bnbLoadSales();
  const key = bnbSaleKey(name);
  let hit = sales.find((s) => s.name && bnbSaleKey(s.name) === key);
  if (!hit) {
    // Fall back to the letters only (AA / BB / CC) if the date didn't match.
    const m = bnbNormSale(name).match(/~\s*([A-Z]{1,3})\b/);
    if (m) hit = sales.find((s) => s.letters === m[1] && !s.name);
  }
  if (!hit) return;
  bnbSetAuto(bnbCategory, hit.category);
  bnbSetAuto(bnbStart, hit.start);
  bnbSetAuto(bnbEnd, hit.end);
}

function bnbApplySite() {
  const on = bnbIsOn();
  document.querySelectorAll(".bnb-only").forEach((el) => el.classList.toggle("hidden", !on));
  if (jnjSellerStartWrap) jnjSellerStartWrap.classList.add("hidden");
  if (jnjPreviewTitle) jnjPreviewTitle.textContent = "BNB Sale Preview";
  if (on) bnbFillFromSale();
}
if (dncSite) {
  dncSite.addEventListener("change", () => { bnbApplySite(); jnjSavePrefs(); });
}
if (jnjSaleName) {
  jnjSaleName.addEventListener("change", () => { if (bnbIsOn()) bnbFillFromSale(); });
}

/* ---- v26.22.0: AI MISTAKE CHECK ----
   After a sale is built, the AI compares (1) each handwritten sheet to the
   typed rows and (2) each lot's main photo to its typed description.
   It ONLY adds orange notes. It never edits, removes, merges or moves rows
   or photos, and it never blocks the Download ZIP button. Notes ride along
   into CHECK-THIS.txt via it._ai_check. */
let bnbAiCheckRunId = 0;

function bnbAiStatus(html, kind) {
  const el = document.getElementById("bnbAiCheckStatus");
  if (!el) return;
  el.classList.remove("hidden", "ok", "warn", "err", "busy");
  if (kind) el.classList.add(kind);
  el.querySelector(".bnb-ai-check-text").innerHTML = html;
}

function bnbPaintAiFlags(it, card) {
  if (!card) card = jnjItemsList.querySelector(`.jnj-item-card[data-row-key="${CSS.escape(it._row_key || "")}"]`);
  if (!card) return;
  card.querySelectorAll(".bnb-ai-flag").forEach(n => n.remove());
  const notes = [...(it._ai_card_note || []), ...(it._ai_split || []), ...(it._ai_check || [])];
  card.classList.toggle("bnb-ai-flagged", notes.length > 0);
  if (!notes.length) return;
  const box = document.createElement("div");
  box.className = "bnb-ai-flag";
  box.innerHTML = `<strong>AI check:</strong> ` + notes.map(n => escapeHtml(n)).join("<br>");
  const desc = card.querySelector(".jnj-item-desc") || card;
  desc.appendChild(box);
}

async function bnbShrinkPhoto(info, maxSide = 768) {
  // Shrink to ~768px in the browser so we don't upload full phone photos.
  try {
    if (info && info.file && window.createImageBitmap) {
      const bmp = await createImageBitmap(info.file);
      const scale = Math.min(1, maxSide / Math.max(bmp.width, bmp.height));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(bmp.width * scale));
      c.height = Math.max(1, Math.round(bmp.height * scale));
      c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
      if (bmp.close) bmp.close();
      const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.8));
      if (blob) return blob;
    }
  } catch {}
  try {
    if (info && info.thumb && info.thumb.startsWith("data:")) {
      return await (await fetch(info.thumb)).blob();
    }
  } catch {}
  return (info && info.file) || null;
}

/* ---- v26.24.0: AI FILLS IN MISSING DIVIDER CARDS ----
   Runs ONLY when there are fewer photo groups than lots (not counting
   SAME PICS lots). Each run of photos between two cards is sent to the AI,
   which says where a different item starts. The most confident breaks are
   used, never more than the number of missing cards. Photos stay in the
   exact order they were taken; nothing is removed or merged. Both lots on
   each side of an AI break get an orange note so they can be checked.
   If the counts already match, this does nothing at all. */
/* ---- v26.26.0: AI LOOKS AT PHOTOS WHOSE QR DID NOT SCAN ----
   The server marks gray photos with no readable QR as qr_question. For each
   one the AI sees the photo before, the photo, the photo after, and the
   descriptions of the lot being shot and the next lot. Only answers with
   confidence 85+ count as a divider card. Photos are never removed. */
async function bnbAiLookAtCards(allPhotoInfos, items, dividerSet, files, statusEl) {
  const qIdx = [];
  for (let i = 0; i < allPhotoInfos.length; i++) {
    const p = allPhotoInfos[i];
    if (p.qr_question === true && !dividerSet.has(i) && p.match_kind === "none") qIdx.push(i);
  }
  if (!qIdx.length || !items.length) return [];
  const byName = new Map();
  for (const f of files || []) {
    if (!f || !f.name) continue;
    byName.set(f.name, f); byName.set(f.name.toLowerCase(), f);
    const leaf = f.name.split("/").pop(); byName.set(leaf, f); byName.set(leaf.toLowerCase(), f);
  }
  const fileOf = (p) => {
    const n = p.filename || ""; const leaf = n.split("/").pop();
    return byName.get(n) || byName.get(n.toLowerCase()) || byName.get(leaf) || byName.get(leaf.toLowerCase()) || null;
  };
  // Where would each photo land with the cards we already have?
  const lotAt = new Array(allPhotoInfos.length).fill(0);
  { let cur = 0, got = false;
    for (let i = 0; i < allPhotoInfos.length; i++) {
      if (dividerSet.has(i)) { if (got && cur + 1 < items.length) { cur++; got = false; } }
      else if (allPhotoInfos[i].match_kind === "none") got = true;
      lotAt[i] = cur;
    } }
  // Only run when something looks off, so good sales stay fast:
  //  - fewer photo groups than lots (a card was missed), or
  //  - a lot with ONE gray photo, or a gray photo next to a card.
  const grpSize = new Map();
  for (let i = 0; i < allPhotoInfos.length; i++) {
    if (dividerSet.has(i) || allPhotoInfos[i].match_kind !== "none") continue;
    grpSize.set(lotAt[i], (grpSize.get(lotAt[i]) || 0) + 1);
  }
  const samePics = items.filter(it => /SAME\s*PICS?/i.test(it.description || "")).length;
  const missing = (items.length - samePics) - grpSize.size;
  if (missing <= 0) {
    // Also gray photos right next to a card that did scan (a card shot
    // twice where one shot did not read ends up inside a lot).
    const lonely = qIdx.filter(i => grpSize.get(lotAt[i]) === 1 || dividerSet.has(i - 1) || dividerSet.has(i + 1));
    if (!lonely.length) { jnjLog("AI-CARD", `skipped: counts match (${grpSize.size} groups, ${items.length} lots) and no gray photos next to a card`); return []; }
    qIdx.length = 0; qIdx.push(...lonely);
  }
  const lotInfo = (k) => items[k] ? { lot: items[k].item_num, description: items[k].description || "" } : null;
  jnjLog("AI-CARD", `missing_cards=${Math.max(0, missing)}`, `checking ${qIdx.length} photo(s) whose QR did not scan`);
  if (statusEl) statusEl.textContent = `AI is looking at ${qIdx.length} photo${qIdx.length === 1 ? "" : "s"} that might be a divider card…`;
  const batches = [];
  for (let i = 0; i < qIdx.length; i += 4) batches.push(qIdx.slice(i, i + 4));
  const accepted = [];
  const deadline = Date.now() + 120000;
  let done = 0;
  const runBatch = async (batch) => {
    const fd = new FormData();
    const cases = [];
    for (const i of batch) {
      const parts = [];
      const blobs = [];
      const add = async (j, tag) => {
        const p = allPhotoInfos[j];
        if (!p) return;
        const b = await bnbShrinkPhoto({ file: fileOf(p), thumb: p.thumb_data_url }, 512);
        if (!b) return;
        blobs.push([b, `${tag}${j}.jpg`]);
        parts.push(tag);
      };
      if (i > 0) await add(i - 1, "before");
      await add(i, "question");
      if (!parts.includes("question")) continue;
      if (i + 1 < allPhotoInfos.length) await add(i + 1, "after");
      for (const [b, n] of blobs) fd.append("photos", b, n);
      const k = lotAt[i];
      cases.push({ index: i, parts, lot_now: lotInfo(k), lot_next: lotInfo(k + 1) });
    }
    if (!cases.length) return;
    fd.append("cases_json", JSON.stringify(cases.map(c => ({ parts: c.parts, lot_now: c.lot_now, lot_next: c.lot_next }))));
    const ctl = new AbortController();
    const tmr = setTimeout(() => ctl.abort(), 45000);
    try {
      const res = await fetch(BNB_CARD_URL, { method: "POST", body: fd, signal: ctl.signal });
      if (!res.ok) throw new Error(`server error (${res.status})`);
      const j = await res.json();
      for (const r of j.cases || []) {
        const c = cases[r.case - 1];
        if (!c) continue;
        const p = allPhotoInfos[c.index];
        jnjLog("AI-CARD", `${p.filename}: is_card=${r.is_card} confidence=${r.confidence} ${r.reason || ""}`);
        if (r.is_card === true && Number(r.confidence) >= 85) {
          accepted.push({ index: c.index, filename: p.filename, reason: r.reason || "" });
        }
      }
    } finally { clearTimeout(tmr); }
  };
  const worker = async () => {
    while (batches.length) {
      if (Date.now() > deadline) { jnjLog("AI-CARD", "time limit reached, stopped early"); return; }
      const b = batches.shift();
      try { await runBatch(b); } catch (e) { jnjLog("AI-CARD-FAIL", e && e.message); }
      done += b.length;
      if (statusEl) statusEl.textContent = `AI is looking at photos that might be a divider card… ${Math.min(done, qIdx.length)}/${qIdx.length}`;
    }
  };
  await Promise.all([worker(), worker(), worker()]);
  accepted.sort((a, b) => a.index - b.index);
  for (const a of accepted) {
    dividerSet.add(a.index);
    allPhotoInfos[a.index]._ai_card = true;
  }
  jnjLog("AI-CARD", `AI found ${accepted.length} divider card(s): [${accepted.map(a => a.filename).join(", ")}]`);
  return accepted;
}

async function bnbFillMissingDividers(allPhotoInfos, items, lookupFile, itemNumByIndex, rowKeyByIndex, statusEl) {
  const itemPh = allPhotoInfos.filter(p => p.match_kind === "order" && typeof p._walk_idx === "number");
  if (!itemPh.length || !items.length) return null;
  const groupsUsed = new Set(itemPh.map(p => p._walk_idx)).size;
  const samePics = items.filter(it => /SAME\s*PICS?/i.test(it.description || "")).length;
  const missing = (items.length - samePics) - groupsUsed;
  if (missing <= 0) return null;

  const groups = [];
  let cur = null;
  for (const p of itemPh) {
    if (!cur || cur.idx !== p._walk_idx) { cur = { idx: p._walk_idx, photos: [] }; groups.push(cur); }
    cur.photos.push(p);
  }
  // v26.24.4: only check the biggest groups (a group holding two lots has
  // extra photos), never more than 3 per missing card and never more than
  // 12 calls, so a sale can't sit here for minutes.
  const toCheck = groups.filter(g => g.photos.length >= 2)
    .sort((a, b) => b.photos.length - a.photos.length)
    .slice(0, Math.min(12, Math.max(6, missing * 4)));
  const GAP_DEADLINE = Date.now() + 90000;
  jnjLog("GAP-FILL", `missing_dividers=${missing}`, `groups=${groups.length}`, `checking=${toCheck.length}`);
  if (statusEl) statusEl.textContent = `${missing} divider card${missing === 1 ? "" : "s"} missing - AI is finding where lots change…`;

  const found = [];
  let done = 0, failed = 0;
  const runOne = async (g) => {
    const lots = items.slice(g.idx, Math.min(items.length, g.idx + missing + 1)).slice(0, 8)
      .map(it => ({ lot: it.item_num, description: it.description }));
    const sel = g.photos.slice(0, 30);
    const fd = new FormData();
    fd.append("lots_json", JSON.stringify(lots));
    for (let i = 0; i < sel.length; i++) {
      const b = await bnbShrinkPhoto({ file: lookupFile(sel[i].filename), thumb: sel[i].thumb_data_url }, 512);
      if (!b) throw new Error("could not read photo " + sel[i].filename);
      fd.append("photos", b, `p${i + 1}.jpg`);
    }
    // v26.24.4: 45 second limit per call. If the AI is slow we skip it.
    const ctl = new AbortController();
    const tmr = setTimeout(() => ctl.abort(), 45000);
    let j;
    try {
      const res = await fetch(BNB_SPLIT_URL, { method: "POST", body: fd, signal: ctl.signal });
      if (!res.ok) throw new Error(`server error (${res.status})`);
      j = await res.json();
    } finally { clearTimeout(tmr); }
    for (const br of j.breaks || []) {
      const p = sel[br.photo - 1];
      if (p) found.push({ p, confidence: Number(br.confidence) || 0, reason: br.reason || "" });
    }
  };
  let next = 0;
  const worker = async () => {
    while (next < toCheck.length) {
      if (Date.now() > GAP_DEADLINE) { jnjLog("GAP-FILL-TIMEUP", `stopped after ${done}/${toCheck.length}`); break; }
      const g = toCheck[next++];
      try { await runOne(g); } catch (e) { failed++; jnjLog("GAP-FILL-FAIL", e && e.message); }
      done++;
      if (statusEl) statusEl.textContent = `finding missing divider cards… ${done}/${toCheck.length}`;
    }
  };
  await Promise.all([worker(), worker(), worker()]);

  found.sort((a, b) => b.confidence - a.confidence);
  const chosen = found.filter(f => f.confidence >= 60).slice(0, missing);
  const chosenSet = new Set(chosen.map(c => c.p));
  jnjLog("GAP-FILL-RESULT", `ai_breaks=${found.length}`, `used=${chosen.length}`, `failed_calls=${failed}`);
  if (chosen.length) {
    let shift = 0;
    for (const p of itemPh) {
      if (chosenSet.has(p)) shift++;
      const ni = Math.min(items.length - 1, p._walk_idx + shift);
      p._final_idx = ni;
      p.item_num_match = itemNumByIndex[ni] || "";
      p.row_key_match = rowKeyByIndex[ni] || "";
    }
    for (const c of chosen) {
      const ni = c.p._final_idx;
      const after = items[ni], before = items[ni - 1];
      const why = c.reason ? ` (${c.reason})` : "";
      if (after) {
        after._ai_split = after._ai_split || [];
        after._ai_split.push(`No divider card before lot ${after.item_num}. AI started it at photo ${c.p.filename}${why}. Check these photos.`);
      }
      if (before) {
        before._ai_split = before._ai_split || [];
        before._ai_split.push(`No divider card after lot ${before.item_num}. AI ended it before photo ${c.p.filename}. Check these photos.`);
      }
    }
  }
  const left = missing - chosen.length;
  // v26.24.1: list each split for the red box, in photo order.
  const spots = chosen
    .map(c => ({ i: allPhotoInfos.indexOf(c.p), ni: c.p._final_idx, file: c.p.filename }))
    .sort((a, b) => a.i - b.i)
    .map(c => `lot ${(items[c.ni - 1] || {}).item_num || "?"} / lot ${(items[c.ni] || {}).item_num || "?"} at photo ${c.file}`);
  return { missing, used: chosen.length, left, failed, spots };
}

async function bnbPostCheck(fd) {
  const res = await fetch(BNB_CHECK_URL, { method: "POST", body: fd });
  if (!res.ok) {
    let msg = `server error (${res.status})`;
    try { const j = await res.json(); msg = j.detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

/* ---- v26.25.0: AI MOVES SHIFTED PHOTOS ----
   A run of 3+ lots whose photos don't match means the photo groups are off
   by one lot (a missed divider card, or a card shot twice where one shot
   was not read). Test: for the first few lots of the run, ask the AI if the
   photo matches the lot BEFORE or the lot AFTER. Only when the answer is
   clear do we slide those photo groups one lot over. Photo order never
   changes, nothing is removed. The spare group at one end is joined to
   its neighbor; the empty lot at the other end gets its photos from the AI
   split of the group next to it (if the AI can't find the split, that lot
   is left empty and marked). */
async function bnbAskSplit(st, files, lotA, lotB) {
  if (!files || files.length < 2) return -1;
  const sel = files.slice(0, 30);
  const fd = new FormData();
  fd.append("lots_json", JSON.stringify([lotA, lotB].map(it => ({ lot: it.item_num, description: it.description || "" }))));
  for (let i = 0; i < sel.length; i++) {
    const b = await bnbShrinkPhoto(st.photos.get(sel[i]), 512);
    if (!b) return -1;
    fd.append("photos", b, `p${i + 1}.jpg`);
  }
  const ctl = new AbortController();
  const tmr = setTimeout(() => ctl.abort(), 45000);
  try {
    const res = await fetch(BNB_SPLIT_URL, { method: "POST", body: fd, signal: ctl.signal });
    if (!res.ok) return -1;
    const j = await res.json();
    const best = (j.breaks || []).filter(b => Number(b.confidence) >= 60)
      .sort((a, b) => Number(b.confidence) - Number(a.confidence))[0];
    if (!best) return -1;
    const n = Number(best.photo) - 1;   // index of the first photo of lotB
    return (n >= 1 && n < sel.length) ? n : -1;
  } catch (e) {
    return -1;
  } finally { clearTimeout(tmr); }
}

async function bnbAutoFixShift(st, run, photoNotes) {
  const items = st.items;
  const ia = items.indexOf(run[0]);
  const ib = items.indexOf(run[run.length - 1]);
  if (ia < 0 || ib < ia) return { skip: "could not find the lots" };
  const ph = (k) => (st.itemPhotos[items[k]._row_key] || []);
  // Safety: every lot from one before to one after must already have photos
  // and must not be a SAME PICS lot, or we leave it alone.
  // v26.25.2: the lot right AFTER the run may be empty. That is exactly what
  // a missed card looks like: every lot slides one early and the last lot
  // ends up with no photos. Before, that empty lot stopped the fix.
  const skip = (why) => { jnjLog("AUTO-FIX", `skip: ${why}`); return { skip: why }; };
  for (let k = Math.max(0, ia - 1); k <= Math.min(items.length - 1, ib + 1); k++) {
    if (/SAME\s*PICS?/i.test(items[k].description || "")) return skip(`lot ${items[k].item_num} is a SAME PICS lot`);
    if (!ph(k).length && k !== ib + 1) return skip(`lot ${items[k].item_num} has no photos`);
  }
  // Ask: does lot k's first photo match lot k-1, or lot k+1?
  const fd = new FormData();
  fd.append("mode", "photos");
  const sent = [];
  for (const it of run.slice(0, 4)) {
    const k = items.indexOf(it);
    const fname = ph(k)[0];
    for (const [tag, j] of [["m", k - 1], ["p", k + 1]]) {
      if (j < 0 || j >= items.length || !(items[j].description || "").trim()) continue;
      const blob = await bnbShrinkPhoto(st.photos.get(fname));
      if (!blob) continue;
      sent.push({ row_key: `SHIFTTEST|${tag}|${k}`, item_num: items[j].item_num, description: items[j].description || "" });
      fd.append("photos", blob, `${sent.length}.jpg`);
    }
  }
  if (sent.length < 2) return skip("not enough photos to test");
  fd.append("rows_json", JSON.stringify(sent));
  const out = await bnbPostCheck(fd);
  const bad = new Set((out.flags || []).filter(f => f.kind === "photo").map(f => f.row_key));
  let plus = 0, minus = 0, nP = 0, nM = 0;
  for (const r of sent) {
    const tag = r.row_key.split("|")[1];
    if (tag === "p") { nP++; if (!bad.has(r.row_key)) plus++; }
    else { nM++; if (!bad.has(r.row_key)) minus++; }
  }
  jnjLog("AUTO-FIX", `lots ${run[0].item_num}-${run[run.length - 1].item_num}: matches next lot ${plus}/${nP}, matches lot before ${minus}/${nM}`);
  let d = 0;
  if (plus >= 2 && plus >= Math.ceil(nP * 0.6) && minus <= 1 && plus > minus) d = 1;
  else if (minus >= 2 && minus >= Math.ceil(nM * 0.6) && plus <= 1 && minus > plus) d = -1;
  if (!d) return skip(`AI was not sure which way (photo matched next lot ${plus} of ${nP}, lot before ${minus} of ${nM})`);
  if (d === 1 && ib + 1 >= items.length) return skip("the shift runs past the last lot");
  if (d === -1 && ia - 1 < 0) return skip("the shift starts at the first lot");

  const old = new Map();
  for (let k = Math.max(0, ia - 1); k <= Math.min(items.length - 1, ib + 1); k++) old.set(k, ph(k).slice());
  const neu = new Map(old);
  let emptyLot = -1, splitOk = false;
  if (d === 1) {
    // Photos sit one lot too early: slide each group one lot later.
    neu.set(ib + 1, [...old.get(ib), ...old.get(ib + 1)]);
    for (let k = ib - 1; k >= ia; k--) neu.set(k + 1, old.get(k));
    // Lot ia's own photos are at the end of lot ia-1's group.
    emptyLot = ia;
    const g = old.get(ia - 1);
    const cut = (ia - 1 >= 0 && g) ? await bnbAskSplit(st, g, items[ia - 1], items[ia]) : -1;
    if (cut > 0) { neu.set(ia - 1, g.slice(0, cut)); neu.set(ia, g.slice(cut)); splitOk = true; }
    else neu.set(ia, []);
  } else {
    // Photos sit one lot too late: slide each group one lot earlier.
    // The first group of the run (often just an extra card shot) joins the
    // lot before it.
    neu.set(ia - 1, [...old.get(ia - 1), ...old.get(ia)]);
    for (let k = ia + 1; k < ib; k++) neu.set(k - 1, old.get(k));
    // The last group of the run holds lot ib-1's photos AND lot ib's own
    // photos (the lot after the run already matches), so split it.
    emptyLot = ib;
    const g = old.get(ib);
    const cut = await bnbAskSplit(st, g, items[ib - 1], items[ib]);
    if (cut > 0) { neu.set(ib - 1, g.slice(0, cut)); neu.set(ib, g.slice(cut)); splitOk = true; }
    else { neu.set(ib - 1, g.slice()); neu.set(ib, []); }
  }
  // Safety: the same photos, in the same order, before and after.
  const keys = [...old.keys()].sort((a, b) => a - b);
  const before = keys.flatMap(k => old.get(k)).join("\n");
  const after = keys.flatMap(k => neu.get(k)).join("\n");
  if (before !== after) return skip("order check failed");

  // v26.26.1: before saving, ask the AI to check the NEW first photos of
  // the moved lots. If they don't mostly match, put everything back.
  {
    const vfd = new FormData();
    vfd.append("mode", "photos");
    const vsent = [];
    for (const k of keys) {
      const list = neu.get(k);
      if (!list.length || list.join("|") === old.get(k).join("|")) continue;
      if (!(items[k].description || "").trim()) continue;
      if (vsent.length >= 10) break;
      const blob = await bnbShrinkPhoto(st.photos.get(list[0]));
      if (!blob) continue;
      vsent.push({ row_key: `VERIFY|${k}`, item_num: items[k].item_num, description: items[k].description || "" });
      vfd.append("photos", blob, `${vsent.length}.jpg`);
    }
    if (vsent.length >= 2) {
      vfd.append("rows_json", JSON.stringify(vsent));
      const vout = await bnbPostCheck(vfd);
      const vbad = new Set((vout.flags || []).filter(f => f.kind === "photo").map(f => f.row_key));
      const good = vsent.filter(r => !vbad.has(r.row_key)).length;
      jnjLog("AUTO-FIX", `verify after move: ${good} of ${vsent.length} moved lots match`);
      if (good < Math.ceil(vsent.length * 0.6)) return skip(`the AI tried moving them but they matched worse (${good} of ${vsent.length}), so it put them back`);
    }
  }

  const lo = keys[0], hi = keys[keys.length - 1];
  for (const k of keys) {
    const it = items[k];
    st.itemPhotos[it._row_key] = neu.get(k);
    for (const f of neu.get(k)) {
      const info = st.photos.get(f);
      if (info) { info.item_num_match = it.item_num; info.row_key_match = it._row_key; }
    }
    const stale = photoNotes.get(it._row_key);
    it._ai_check = (it._ai_check || []).filter(n => n !== stale);
    if (k === emptyLot && !splitOk) {
      it._ai_check.unshift(`AI moved photos because they looked shifted, but could not find this lot's own photos. They are probably at the end of the lot before - drag them here.`);
    } else if (k === emptyLot) {
      it._ai_check.unshift(`AI moved photos because they looked shifted and split this lot off the lot before. Check these photos.`);
    } else if (neu.get(k).join("|") !== old.get(k).join("|")) {
      it._ai_check.unshift(`AI moved photos into this lot because they looked shifted. Check these photos.`);
      if (d === -1 && k === ia - 1 && old.get(ia).length === 1) {
        it._ai_check.unshift(`The last photo in this lot (${old.get(ia)[0]}) is probably an extra divider card shot. Drag it to Unmatched if so.`);
      }
    }
  }
  const changed = keys.filter(k => neu.get(k).join("|") !== old.get(k).join("|"));
  const range = changed.length ? `${items[changed[0]].item_num} to ${items[changed[changed.length - 1]].item_num}` : `${items[lo].item_num} to ${items[hi].item_num}`;
  const summary = `Photos looked shifted around lot ${run[0].item_num}, so the AI moved the photos for lots ${range} one lot ${d === 1 ? "later" : "earlier"}, keeping them in order.`
    + (splitOk ? "" : ` It could not find the photos for lot ${items[emptyLot].item_num} - drag them in.`)
    + " Those lots are marked in orange.";
  jnjLog("AUTO-FIX", summary);
  return { range, summary, d, splitOk };
}

async function bnbRunAiCheck() {
  const st = jnjState;
  if (!st || !st.items || !st.items.length) return;
  const runId = ++bnbAiCheckRunId;
  const stillCurrent = () => jnjState === st && runId === bnbAiCheckRunId;
  const btn = document.getElementById("bnbAiCheckBtn");
  if (btn) btn.disabled = true;

  st.items.forEach(it => { it._ai_check = []; bnbPaintAiFlags(it); });
  st.aiMissing = [];
  const byKey = new Map(st.items.map(it => [it._row_key, it]));
  const addFlags = (flags) => {
    for (const f of flags || []) {
      const it = byKey.get(f.row_key);
      if (!it || !f.note) continue;
      it._ai_check = it._ai_check || [];
      if (!it._ai_check.includes(f.note)) it._ai_check.push(f.note);
      bnbPaintAiFlags(it);
    }
  };
  const errors = [];

  // 1) Sheets vs typed rows
  const sheetFiles = st.sheetFiles || [];
  for (let s = 0; s < sheetFiles.length; s++) {
    if (!stillCurrent()) return;
    const rows = st.items.filter(it => it._sheet_file_idx === s);
    if (!rows.length) continue;
    bnbAiStatus(`AI check: reading sheet ${s + 1} of ${sheetFiles.length} against the typed rows…`, "busy");
    try {
      const fd = new FormData();
      fd.append("mode", "sheet");
      fd.append("sheet", sheetFiles[s]);
      fd.append("rows_json", JSON.stringify(rows.map(it => ({
        row_key: it._row_key, item_num: it.item_num, lot_code: it.lot_code || "", description: it.description || "",
      }))));
      const out = await bnbPostCheck(fd);
      if (!stillCurrent()) return;
      addFlags(out.flags);
      for (const m of out.missing_rows || []) st.aiMissing.push(`Sheet ${s + 1}: ${m}`);
      jnjLog("AI-CHECK", `sheet ${s + 1}: ${(out.flags || []).length} flags, ${(out.missing_rows || []).length} missing`);
    } catch (e) {
      errors.push(`sheet ${s + 1}: ${e.message || e}`);
      jnjLog("AI-CHECK", `sheet ${s + 1} failed: ${e.message || e}`);
    }
  }

  // 2) Main photo vs typed description, 10 lots per request
  const withPhoto = st.items.filter(it => ((st.itemPhotos[it._row_key] || []).length > 0) && (it.description || "").trim());
  // v26.24.2: remember which lots were checked and which photos didn't
  // match, so we can spot a run of mismatches (= photos shifted).
  const photoChecked = new Set();
  const photoBad = new Set();
  const photoNotes = new Map();  // v26.25.0: so moved lots can drop stale photo notes
  const batches = [];
  for (let i = 0; i < withPhoto.length; i += 10) batches.push(withPhoto.slice(i, i + 10));
  let done = 0;
  const worker = async () => {
    while (batches.length) {
      const batch = batches.shift();
      if (!stillCurrent()) return;
      try {
        const fd = new FormData();
        fd.append("mode", "photos");
        const sent = [];
        for (const it of batch) {
          const fname = (st.itemPhotos[it._row_key] || [])[0];
          const blob = await bnbShrinkPhoto(st.photos.get(fname));
          if (!blob) continue;
          sent.push({ row_key: it._row_key, item_num: it.item_num, description: it.description || "" });
          fd.append("photos", blob, `${sent.length}.jpg`);
        }
        fd.append("rows_json", JSON.stringify(sent));
        if (sent.length) {
          const out = await bnbPostCheck(fd);
          if (!stillCurrent()) return;
          addFlags(out.flags);
          for (const r of sent) photoChecked.add(r.row_key);
          for (const f of out.flags || []) if (f.kind === "photo") { photoBad.add(f.row_key); if (f.note) photoNotes.set(f.row_key, f.note); }
        }
      } catch (e) {
        errors.push(`photos: ${e.message || e}`);
        jnjLog("AI-CHECK", `photo batch failed: ${e.message || e}`);
      }
      done += batch.length;
      if (stillCurrent()) bnbAiStatus(`AI check: comparing photos to descriptions… ${done} of ${withPhoto.length} lots`, "busy");
    }
  };
  if (withPhoto.length) {
    bnbAiStatus(`AI check: comparing photos to descriptions… 0 of ${withPhoto.length} lots`, "busy");
    await Promise.all([worker(), worker(), worker()]);
  }
  if (!stillCurrent()) return;

  // v26.24.2: SHIFTED-PHOTOS WARNING. 3 or more checked lots in a row whose
  // photos don't match usually means a divider card is missing just before
  // the first of them, and every lot after it is off by one. Only a
  // warning: nothing is moved.
  const shifted = [];
  {
    // v26.26.1: ONE lot that "matched" in the middle of a run does not end
    // it (the AI sometimes calls a wrong photo a match, like lot 9050 on the
    // October 1 sale, which split one shift into pieces).
    let run = [];
    let held = null;
    const flush = () => { if (run.length >= 3) shifted.push(run.slice()); run = []; held = null; };
    for (const it of st.items) {
      if (!photoChecked.has(it._row_key)) continue;   // no photo checked: skip, don't break the run
      if (photoBad.has(it._row_key)) {
        if (held) { run.push(held); held = null; }
        run.push(it);
      } else if (run.length >= 2 && !held) {
        held = it;
      } else {
        flush();
      }
    }
    flush();
  }
  // v26.25.0: the AI now MOVES the photos when it is sure which way they
  // shifted. Photos keep the exact order they were taken in; no photo and
  // no lot is ever removed. If the AI is not sure, it only warns like before.
  const fixed = [];
  const warnOnly = [];
  for (const r of shifted) {
    if (!stillCurrent()) return;
    bnbAiStatus(`AI check: photos look shifted at lot ${r[0].item_num}, working out how to fix it…`, "busy");
    let res = null;
    try { res = await bnbAutoFixShift(st, r, photoNotes); }
    catch (e) { jnjLog("AUTO-FIX", `failed at lot ${r[0].item_num}: ${e && e.message}`); }
    if (!stillCurrent()) return;
    if (res && !res.skip) fixed.push(res); else { r._why = (res && res.skip) || "the AI check could not finish"; warnOnly.push(r); }
  }
  for (const r of warnOnly) {
    const first = r[0];
    first._ai_check = first._ai_check || [];
    first._ai_check.unshift(`Photos look shifted starting here (${r.length} lots in a row don't match). A divider card is probably missing just before lot ${first.item_num}. Nothing was moved because ${r._why}.`);
    bnbPaintAiFlags(first);
  }
  if (fixed.length) jnjRenderPreview();
  if (shifted.length) {
    const lines = [];
    for (const f of fixed) lines.push(f.summary);
    for (const r of warnOnly) lines.push(`Photos look shifted starting at lot ${r[0].item_num} (${r.length} lots in a row, through lot ${r[r.length - 1].item_num}). Nothing was moved there because ${r._why} - drag the photos to fix.`);
    jnjShowPhotoNotice(lines.join(" "));
    jnjLog("AI-CHECK", `shifted runs: fixed=${fixed.length} warn=${warnOnly.length} | ${lines.join(" | ")}`);
  }

  const flagged = st.items.filter(it => (it._ai_check || []).length).length;
  const parts = [];
  if (fixed.length) parts.push(`<strong>AI moved photos</strong> ${fixed.map(f => `for lots ${escapeHtml(f.range)}`).join(" and ")} because they looked shifted. Those lots are marked in orange - check them.`);
  if (warnOnly.length) parts.push(`<strong>Photos look shifted</strong> ${warnOnly.map(r => `starting at lot ${escapeHtml(String(r[0].item_num))}`).join(" and ")}. A divider card is probably missing near there.`);
  if (flagged) parts.push(`${flagged} row${flagged === 1 ? "" : "s"} to look at (orange notes below).`);
  if (st.aiMissing.length) parts.push(`Handwritten rows that may not have been typed:<br>` + st.aiMissing.map(m => "&bull; " + escapeHtml(m)).join("<br>"));
  if (errors.length) parts.push(`Part of the check could not finish (${escapeHtml(errors[0])}${errors.length > 1 ? ` and ${errors.length - 1} more` : ""}).`);
  if (!parts.length) parts.push("Nothing looks wrong.");
  parts.push(fixed.length ? "Nothing else was changed. You can still build the ZIP any time." : "Nothing was changed. You can still build the ZIP any time.");
  bnbAiStatus(`<strong>AI check done.</strong> ` + parts.join(" "), errors.length ? "err" : (flagged || st.aiMissing.length ? "warn" : "ok"));
  if (btn) btn.disabled = false;
}

async function bnbDownloadZip() {
  if (!jnjState) return;
  const saleName = jnjSaleName.value.trim();
  if (!saleName) { toast("Please enter the Category / Sale name."); jnjSaleName.focus(); return; }
  await bnbFillFromSale();
  const category = (bnbCategory && bnbCategory.value.trim()) || "";

  jnjSavePrefs();

  jnjDownloadBtn.disabled = true;
  const originalText = jnjDownloadBtn.textContent;
  jnjDownloadBtn.textContent = "Building zip…";

  try {
    // Same order-safe photo map as the J&J export. The BNB server looks
    // photos up by _row_key first, then item number.
    const photoMap = {};
    for (const it of jnjState.items) {
      const bucketKey = it._row_key || it.item_num;
      const fnames = (jnjState.itemPhotos && jnjState.itemPhotos[bucketKey]) || [];
      for (const fname of fnames) photoMap[fname] = it._row_key || it.item_num;
    }

    const fd = new FormData();
    fd.append("sale_name", saleName);
    fd.append("category", category);
    fd.append("start_dt", (bnbStart && bnbStart.value.trim()) || "");
    fd.append("end_dt", (bnbEnd && bnbEnd.value.trim()) || "");
    fd.append("stagger_every", "30");
    fd.append("id_code", jnjSellerId.value.trim());
    fd.append("items_json", JSON.stringify(jnjState.items));
    fd.append("photo_map_json", JSON.stringify(photoMap));
    let attachedCount = 0;
    for (const fname of Object.keys(photoMap)) {
      const info = jnjState.photos.get(fname);
      if (!info || !info.file) continue;
      fd.append("photos", info.file, fname);
      attachedCount++;
    }
    jnjLog("BNB-ZIP", `photoMap ${Object.keys(photoMap).length} entries; attached ${attachedCount} photos; category=${category || "(auto)"}`);

    const res = await fetch(BNB_ZIP_URL, { method: "POST", body: fd });
    if (!res.ok) {
      let msg = `server error (${res.status})`;
      try { const j = await res.json(); msg = j.detail || msg; } catch {}
      throw new Error(msg);
    }
    const blob = await res.blob();
    const cd = res.headers.get("Content-Disposition") || "";
    const match = cd.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : `bnb-sale-${jnjState.items.length}lots.zip`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
    toast("ZIP downloaded. Open CHECK-THIS.txt");
  } catch (e) {
    console.error(e);
    toast(e.message || "Download failed");
  } finally {
    jnjDownloadBtn.disabled = false;
    jnjDownloadBtn.textContent = originalText;
  }
}

/* ---- STAGING WORKFLOW ----
   iOS Safari can only pick photos OR files in a single picker session, not
   both. So we let the user stage the sheet and the photos in TWO separate
   picks, watch them accumulate in a preview list, then hit "Build sale" when
   they're ready. Drag-and-drop still works for desktop — dropped files just
   get merged into the staged list instead of firing the API immediately.
*/

const jnjSheetInput = document.getElementById("jnjSheetInput");
const jnjPhotosInput = document.getElementById("jnjPhotosInput");
const jnjAddSheetBtn = document.getElementById("jnjAddSheetBtn");
const jnjAddPhotosBtn = document.getElementById("jnjAddPhotosBtn");
const jnjBuildBtn = document.getElementById("jnjBuildBtn");
const jnjClearStagedBtn = document.getElementById("jnjClearStagedBtn");
const jnjStagedList = document.getElementById("jnjStagedList");
const jnjStageActions = document.getElementById("jnjStageActions");

// Keep only real image files. Drops:
//   - zero-byte entries (Windows "folder" drops)
//   - dotfiles and macOS .DS_Store / Thumbs.db
//   - non-image mime types (PDFs are handled separately as the sheet)
function isUsablePhoto(f) {
  if (!f) return false;
  if (!f.size || f.size <= 0) return false;
  const name = (f.name || "").toLowerCase();
  if (name.startsWith(".")) return false;
  if (name === "thumbs.db" || name === "desktop.ini") return false;
  const type = (f.type || "").toLowerCase();
  if (type.startsWith("image/")) return true;
  // Fallback for files with no mime type — check extension
  return /\.(jpe?g|png|heic|heif|webp|gif|bmp|tiff?)$/i.test(name);
}

function isZipFile(f) {
  if (!f) return false;
  const name = (f.name || "").toLowerCase();
  const type = (f.type || "").toLowerCase();
  return name.endsWith(".zip") || type === "application/zip" || type === "application/x-zip-compressed";
}

/* -------------------- v26: Zip expansion for photo archives --------------
   When Dave drops (or picks) a .zip that contains photos, we unpack it in
   the browser via JSZip and return the photos as regular File objects so
   the rest of the pipeline treats them like any other drop.
   Notes:
   - Sheets (PDF) inside a zip are extracted too and returned in .sheets
   - Non-image / non-pdf entries are silently skipped
   - macOS __MACOSX/ metadata folders and .DS_Store are skipped
   - Nested folders inside the zip are walked (relativePath preserved as name)
   - If JSZip failed to load (offline), returns null and caller shows a toast */
async function jnjExpandZip(zipFile) {
  if (typeof JSZip === "undefined") return null;
  try {
    const jz = await JSZip.loadAsync(zipFile);
    const photos = [];
    const sheets = [];
    const entries = Object.values(jz.files);
    for (const entry of entries) {
      if (entry.dir) continue;
      const path = entry.name || "";
      // Skip macOS metadata folders and hidden junk
      if (path.startsWith("__MACOSX/") || path.includes("/.DS_Store") || path.endsWith("/.DS_Store") || path === ".DS_Store") continue;
      const leaf = path.split("/").pop() || path;
      if (leaf.startsWith(".") || leaf.toLowerCase() === "thumbs.db" || leaf.toLowerCase() === "desktop.ini") continue;
      const lower = leaf.toLowerCase();
      const isPdf = lower.endsWith(".pdf");
      const isImg = /\.(jpe?g|png|heic|heif|webp|gif|bmp|tiff?)$/i.test(lower);
      if (!isPdf && !isImg) continue;
      // Extract as Blob and wrap in a File so downstream code has .name/.size/.type
      const blob = await entry.async("blob");
      if (!blob.size) continue;
      // Best-effort mime type
      let mime = blob.type || "";
      if (!mime) {
        if (isPdf) mime = "application/pdf";
        else if (/\.jpe?g$/i.test(lower)) mime = "image/jpeg";
        else if (/\.png$/i.test(lower)) mime = "image/png";
        else if (/\.heic$/i.test(lower)) mime = "image/heic";
        else if (/\.heif$/i.test(lower)) mime = "image/heif";
        else if (/\.webp$/i.test(lower)) mime = "image/webp";
        else if (/\.gif$/i.test(lower)) mime = "image/gif";
        else if (/\.bmp$/i.test(lower)) mime = "image/bmp";
        else if (/\.tiff?$/i.test(lower)) mime = "image/tiff";
      }
      const file = new File([blob], leaf, { type: mime, lastModified: (entry.date && entry.date.getTime()) || Date.now() });
      if (isPdf) sheets.push(file);
      else photos.push(file);
    }
    return { photos, sheets, entries: entries.length };
  } catch (err) {
    console.warn("Failed to unzip", zipFile.name, err);
    window.__jnjLastZipErr = String((err && err.message) || err || "unknown error").slice(0, 160);
    return null;
  }
}

/* v26.22.1: if the zip helper (JSZip) did not load from the first web
   address (slow phone signal, blocked CDN), try two backup addresses
   before giving up. Before this, a missed load meant the zip was quietly
   skipped and the panel said "Still need: at least 1 photo". */
function jnjLoadScript(url) {
  return new Promise((resolve) => {
    const s = document.createElement("script");
    s.src = url;
    s.onload = () => resolve(true);
    s.onerror = () => resolve(false);
    document.head.appendChild(s);
  });
}
async function jnjEnsureJSZip() {
  if (typeof JSZip !== "undefined") return true;
  const backups = [
    "https://unpkg.com/jszip@3.10.1/dist/jszip.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/jszip/3.10.1/jszip.min.js",
  ];
  for (const url of backups) {
    await jnjLoadScript(url);
    if (typeof JSZip !== "undefined") return true;
  }
  return false;
}

/* v26.22.1: a zip problem now shows the red box (stays up until closed)
   instead of a 2-second popup that was easy to miss. */
function jnjReportZipProblems(zipReports) {
  const bad = zipReports.filter(r => !r.ok);
  const empty = zipReports.filter(r => r.ok && !r.photos && !r.sheets);
  const lines = [];
  for (const r of bad) {
    lines.push(`Couldn't open the zip "${r.name}"${r.err ? " (" + r.err + ")" : ""}. Try unzipping it on the computer and adding the photos from the folder.`);
  }
  for (const r of empty) {
    lines.push(`The zip "${r.name}" opened but no photos were found inside (${r.entries || 0} files in it).`);
  }
  if (lines.length && typeof jnjShowErrorBanner === "function") {
    jnjShowErrorBanner(lines.join(" "));
  }
}

/* -------------------- v26: Split incoming file list; expand any zips ----- */
async function jnjExpandFileListZips(files) {
  const out = [];
  const zipReports = [];
  for (const f of files) {
    if (isZipFile(f)) {
      const expanded = await jnjExpandZip(f);
      if (!expanded) {
        zipReports.push({ name: f.name, ok: false, err: typeof JSZip === "undefined" ? "zip helper didn't load" : (window.__jnjLastZipErr || "") });
        continue;
      }
      // Push extracted photos + sheets as first-class files so the caller's
      // existing PDF-vs-image split logic classifies them normally.
      for (const p of expanded.photos) out.push(p);
      for (const s of expanded.sheets) out.push(s);
      zipReports.push({ name: f.name, ok: true, photos: expanded.photos.length, sheets: expanded.sheets.length, entries: expanded.entries || 0 });
    } else {
      out.push(f);
    }
  }
  return { files: out, zipReports };
}

// Staged files live here until the user taps Build.
// v23: jnjStaged.sheets is now an ARRAY so Dave can stage multiple hand-drawn
// intake sheets in one batch. Each sheet gets its own boxed seller # applied
// to its own items downstream.
let jnjStaged = { sheets: [], photos: [] };

// v25.27: staged-list is now COLLAPSIBLE. When Ashley stages 200+ photos
// the individual rows push the Build button off-screen. We show only the
// summary chip + Build/Clear buttons by default, and hide the file list
// behind a "Show files" toggle. Persist the open/closed state on window
// so it survives re-renders.
if (typeof window.__jnjStagedOpen === "undefined") window.__jnjStagedOpen = false;

function jnjRenderStaged() {
  const hasAny = jnjStaged.sheets.length > 0 || jnjStaged.photos.length > 0;
  jnjStagedList.style.display = hasAny ? "block" : "none";
  jnjStageActions.style.display = hasAny ? "flex" : "none";

  const rows = [];
  jnjStaged.sheets.forEach((s, i) => {
    const label = jnjStaged.sheets.length > 1 ? `SHEET ${i+1}` : "SHEET";
    rows.push(`<div class="jnj-staged-row" style="display:flex;align-items:center;gap:10px;padding:8px 12px;background:rgba(147,112,255,0.08);border:1px solid rgba(147,112,255,0.25);border-radius:8px;margin-bottom:6px;">
      <span style="font-size:11px;font-weight:600;color:#9370ff;letter-spacing:0.5px;">${label}</span>
      <span style="flex:1;font-size:13px;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.name || "(no name)")}</span>
      <span style="font-size:11px;color:var(--muted);">${(s.size/1024).toFixed(0)} KB</span>
      <button type="button" data-remove-sheet="${i}" class="ghost-btn" style="padding:2px 8px;font-size:12px;">Remove</button>
    </div>`);
  });
  jnjStaged.photos.forEach((p, i) => {
    rows.push(`<div class="jnj-staged-row" style="display:flex;align-items:center;gap:10px;padding:6px 12px;font-size:13px;">
      <span style="font-size:11px;color:var(--muted);width:32px;flex-shrink:0;">${i+1}.</span>
      <span style="flex:1;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(p.name || "photo")}</span>
      <span style="font-size:11px;color:var(--muted);">${(p.size/1024).toFixed(0)} KB</span>
      <button type="button" data-remove-photo="${i}" class="ghost-btn" style="padding:2px 8px;font-size:12px;">Remove</button>
    </div>`);
  });

  if (hasAny) {
    const total = jnjStaged.sheets.length + jnjStaged.photos.length;
    const missing = [];
    if (jnjStaged.sheets.length === 0) missing.push("at least 1 sheet");
    if (jnjStaged.photos.length === 0) missing.push("at least 1 photo");

    const summary = missing.length
      ? `<div style="font-size:13px;color:#ff9a3d;font-weight:600;">Still need: ${missing.join(" and ")}</div>`
      : `<div style="font-size:13px;color:#3ecf8e;font-weight:600;">Ready — ${jnjStaged.sheets.length} sheet${jnjStaged.sheets.length === 1 ? "" : "s"} + ${jnjStaged.photos.length} photo${jnjStaged.photos.length === 1 ? "" : "s"} (${total} files)</div>`;

    const isOpen = window.__jnjStagedOpen;
    const toggleLabel = isOpen ? `▼ Hide files` : `▶ Show files (${total})`;

    const listStyle = isOpen
      ? "max-height:280px;overflow-y:auto;margin-top:10px;padding:6px;background:rgba(255,255,255,0.02);border-radius:8px;border:1px solid var(--border);"
      : "display:none;";

    jnjStagedList.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
        ${summary}
        <button type="button" id="jnjToggleFiles" class="ghost-btn" style="padding:4px 10px;font-size:12px;flex-shrink:0;">${toggleLabel}</button>
      </div>
      <div id="jnjStagedFilesList" style="${listStyle}">${rows.join("")}</div>
    `;

    const toggleBtn = jnjStagedList.querySelector("#jnjToggleFiles");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", (e) => {
        e.preventDefault();
        window.__jnjStagedOpen = !window.__jnjStagedOpen;
        jnjRenderStaged();
      });
    }
  }
  jnjBuildBtn.disabled = !(jnjStaged.sheets.length > 0 && jnjStaged.photos.length > 0);
  jnjBuildBtn.style.opacity = jnjBuildBtn.disabled ? "0.5" : "1";
}

// Remove buttons on staged rows
jnjStagedList.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  if (btn.dataset.removeSheet !== undefined) {
    const idx = parseInt(btn.dataset.removeSheet, 10);
    if (!isNaN(idx)) {
      jnjStaged.sheets.splice(idx, 1);
      jnjRenderStaged();
    }
  } else if (btn.dataset.removePhoto !== undefined) {
    const idx = parseInt(btn.dataset.removePhoto, 10);
    if (!isNaN(idx)) {
      jnjStaged.photos.splice(idx, 1);
      jnjRenderStaged();
    }
  }
});

// Wire the two staged inputs
jnjAddSheetBtn.addEventListener("click", (e) => {
  e.preventDefault();
  jnjSheetInput.click();
});
jnjAddPhotosBtn.addEventListener("click", (e) => {
  e.preventDefault();
  jnjPhotosInput.click();
});

jnjSheetInput.addEventListener("change", (e) => {
  // v23: accept multiple sheets. Dedupe by name+size so a user re-selecting
  // the same file twice doesn't add it a second time.
  const files = Array.from(e.target.files || []);
  for (const f of files) {
    if (!jnjStaged.sheets.some(s => s.name === f.name && s.size === f.size)) {
      jnjStaged.sheets.push(f);
    }
  }
  jnjRenderStaged();
  jnjSheetInput.value = "";
});

async function jnjIngestPhotos(fileList) {
  const raw = Array.from(fileList || []);
  // v26: if any of the picked files is a .zip, unpack it first so its
  // inside photos become first-class Files staged for build.
  const hasZip = raw.some(isZipFile);
  let working = raw;
  let zipReports = [];
  if (hasZip) {
    if (!(await jnjEnsureJSZip())) {
      jnjShowErrorBanner("Couldn't load the unzip helper on this device. Unzip the photos on the computer first, then add them from the folder.");
      toast("Can't unzip — offline or blocked. Please unzip on your computer first.");
      return;
    }
    toast("Unzipping…");
    const expanded = await jnjExpandFileListZips(raw);
    working = expanded.files;
    zipReports = expanded.zipReports;
    // Also stage any PDF sheets found inside the zip.
    for (const f of working) {
      const isPdf = (f.name || "").toLowerCase().endsWith(".pdf") || f.type === "application/pdf";
      if (isPdf) {
        if (!jnjStaged.sheets.some(s => s.name === f.name && s.size === f.size)) {
          jnjStaged.sheets.push(f);
        }
      }
    }
  }
  const kept = working.filter(isUsablePhoto);
  const dropped = working.length - kept.length - working.filter(f => (f.name||"").toLowerCase().endsWith(".pdf")).length;
  for (const f of kept) {
    // Avoid duplicates by name+size
    if (!jnjStaged.photos.some(p => p.name === f.name && p.size === f.size)) {
      jnjStaged.photos.push(f);
    }
  }
  jnjRenderStaged();
  jnjReportZipProblems(zipReports);
  if (zipReports.length) {
    const okZips = zipReports.filter(r => r.ok);
    const badZips = zipReports.filter(r => !r.ok);
    const parts = [];
    if (okZips.length) {
      const totalPhotos = okZips.reduce((s, r) => s + r.photos, 0);
      const totalSheets = okZips.reduce((s, r) => s + r.sheets, 0);
      parts.push(`Unzipped ${okZips.length} archive${okZips.length===1?"":"s"} — ${totalPhotos} photo${totalPhotos===1?"":"s"}${totalSheets ? `, ${totalSheets} sheet${totalSheets===1?"":"s"}` : ""}.`);
    }
    if (badZips.length) {
      parts.push(`Couldn't open ${badZips.length} zip${badZips.length===1?"":"s"}: ${badZips.map(r => r.name).join(", ")}`);
    }
    if (dropped > 0) parts.push(`Skipped ${dropped} non-image file${dropped===1?"":"s"}.`);
    toast(parts.join(" "));
  } else if (dropped > 0) {
    toast(`Added ${kept.length} photos (skipped ${dropped} non-image or empty file${dropped === 1 ? "" : "s"}).`);
  }
}

jnjPhotosInput.addEventListener("change", async (e) => {
  await jnjIngestPhotos(e.target.files);
  jnjPhotosInput.value = "";
});

jnjClearStagedBtn.addEventListener("click", () => {
  // v25.57: "Clear data" now behaves like a full page reload for sale data.
  // Previously it only wiped the staged file list — but jnjState (the built
  // preview) held on to the previous sale's photo Map, so a rebuild after
  // Clear could pair NEW items with OLD photos. Now we also blow away the
  // preview state and revoke any thumbnail object URLs.
  jnjStaged = { sheets: [], photos: [] };
  jnjResetState();
  // Reset file inputs too so re-picking the same filename doesn't get
  // silently ignored by the browser.
  try { jnjSheetInput.value = ""; } catch {}
  try { jnjPhotosInput.value = ""; } catch {}
  jnjRenderStaged();
});

jnjBuildBtn.addEventListener("click", () => {
  if (jnjStaged.sheets.length === 0 || jnjStaged.photos.length === 0) return;
  // v23: hand jnjHandleFiles a struct so we don't have to guess sheets-vs-photos
  // by filename or size. The staged UI already knows which are sheets.
  jnjHandleFiles({ sheets: [...jnjStaged.sheets], photos: [...jnjStaged.photos] });
});

// Drag-and-drop desktop path — dropped files merge into staged list.
// v23: .pdf files (any number) go into the sheets array; images go into photos.
// If Dave drops phone photos of handwritten sheets (no PDFs), he needs to use
// the "1. Add sheet(s)" button to tell us which JPEGs are sheets vs items.
["dragenter", "dragover"].forEach(ev =>
  jnjDropZone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    if (!e.dataTransfer.types.includes("application/x-jnj-photo")) {
      jnjDropZone.classList.add("drag-over");
    }
  })
);
["dragleave", "drop"].forEach(ev =>
  jnjDropZone.addEventListener(ev, (e) => {
    e.preventDefault(); e.stopPropagation();
    jnjDropZone.classList.remove("drag-over");
  })
);
// Read ALL entries from a directory reader. Chrome returns ~100 per call,
// so we have to keep calling readEntries() until it returns an empty array.
// CRITICAL: the entry objects become invalid once the drop event handler
// returns control to the browser, so we must aggressively read everything
// before doing any other async work.
function readAllEntries(reader) {
  return new Promise((resolve, reject) => {
    const all = [];
    const readBatch = () => {
      reader.readEntries(
        (entries) => {
          if (!entries.length) {
            resolve(all);
          } else {
            all.push(...entries);
            // Recurse immediately — no await between calls, no delay.
            readBatch();
          }
        },
        (err) => reject(err)
      );
    };
    readBatch();
  });
}

// Recursively walk a dropped folder via FileSystemEntry API.
// Uses readAllEntries() to defeat the 100-per-batch limit.
async function walkEntry(entry, out) {
  if (!entry) return;
  if (entry.isFile) {
    await new Promise((res) => entry.file((f) => { out.push(f); res(); }, () => res()));
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    let entries;
    try {
      entries = await readAllEntries(reader);
    } catch {
      entries = [];
    }
    for (const child of entries) await walkEntry(child, out);
  }
}

jnjDropZone.addEventListener("drop", async (e) => {
  if (e.dataTransfer.types.includes("application/x-jnj-photo")) return;

  // Try FileSystemEntry path first — this expands dropped folders.
  // IMPORTANT: grab all entries synchronously before any await, otherwise
  // Chrome invalidates the DataTransferItem list.
  const items = e.dataTransfer.items ? Array.from(e.dataTransfer.items) : [];
  const entriesFirst = [];
  const fallbackFiles = Array.from(e.dataTransfer.files || []);
  for (const it of items) {
    if (it.kind !== "file") continue;
    const entry = it.webkitGetAsEntry && it.webkitGetAsEntry();
    if (entry) entriesFirst.push(entry);
  }

  const collected = [];
  const usedEntryApi = entriesFirst.length > 0;
  for (const entry of entriesFirst) {
    await walkEntry(entry, collected);
  }
  let files = usedEntryApi ? collected : fallbackFiles;
  if (!files.length) return;

  // v26: expand any .zip archives inline before classification, so photos
  // and sheets packed in a zip land in the right buckets automatically.
  let zipReports = [];
  if (files.some(isZipFile)) {
    if (!(await jnjEnsureJSZip())) {
      jnjShowErrorBanner("Couldn't load the unzip helper on this device. Unzip the photos on the computer first, then add them from the folder.");
      toast("Can't unzip — offline or blocked. Please unzip on your computer first.");
      return;
    }
    toast("Unzipping…");
    const expanded = await jnjExpandFileListZips(files);
    files = expanded.files;
    zipReports = expanded.zipReports;
  }

  let droppedCount = 0;
  for (const f of files) {
    const name = (f.name || "").toLowerCase();
    const isPdf = name.endsWith(".pdf") || f.type === "application/pdf";
    if (isPdf) {
      // v23: allow multiple PDF sheets, dedupe by name+size.
      if (!jnjStaged.sheets.some(s => s.name === f.name && s.size === f.size)) {
        jnjStaged.sheets.push(f);
      }
    } else if (isUsablePhoto(f)) {
      if (!jnjStaged.photos.some(p => p.name === f.name && p.size === f.size)) {
        jnjStaged.photos.push(f);
      }
    } else {
      droppedCount++;
    }
  }
  jnjRenderStaged();
  jnjReportZipProblems(zipReports);
  // Always confirm how many photos landed — makes silent losses obvious.
  const total = files.length;
  const staged = jnjStaged.photos.length;
  let summary = `Received ${total} file${total === 1 ? "" : "s"}, staged ${staged} photo${staged === 1 ? "" : "s"}${droppedCount > 0 ? `, skipped ${droppedCount} non-image` : ""}.`;
  if (zipReports.length) {
    const okZips = zipReports.filter(r => r.ok);
    const badZips = zipReports.filter(r => !r.ok);
    if (okZips.length) {
      summary = `Unzipped ${okZips.length} archive${okZips.length===1?"":"s"}. ` + summary;
    }
    if (badZips.length) {
      summary += ` Couldn't open: ${badZips.map(r => r.name).join(", ")}.`;
    }
  }
  toast(summary);
});

// Fallback legacy input — keep for anything still referencing jnjFileInput.
jnjFileInput.addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  for (const f of files) {
    const name = (f.name || "").toLowerCase();
    const isPdf = name.endsWith(".pdf") || f.type === "application/pdf";
    if (isPdf) {
      if (!jnjStaged.sheets.some(s => s.name === f.name && s.size === f.size)) {
        jnjStaged.sheets.push(f);
      }
    } else if (!jnjStaged.photos.some(p => p.name === f.name && p.size === f.size)) {
      jnjStaged.photos.push(f);
    }
  }
  jnjRenderStaged();
  jnjFileInput.value = "";
});

// Initial render (disables Build until files staged)
jnjRenderStaged();

// Stamp the build ID as a floating badge so we can visually confirm the deploy
// landed — both in the footer (small) AND as a corner badge (impossible to miss).
try {
  const footer = document.querySelector(".app-footer");
  if (footer) {
    const stamp = document.createElement("div");
    stamp.style.cssText = "margin-top:6px;font-size:11px;opacity:0.5;";
    stamp.textContent = `Build: ${BUILD_ID}`;
    footer.appendChild(stamp);
  }
  // Also add a fixed-position badge in the bottom-right corner so it's
  // visible from any part of the page without scrolling.
  const badge = document.createElement("div");
  badge.id = "buildIdBadge";
  badge.style.cssText = "position:fixed;bottom:8px;right:8px;z-index:9998;background:rgba(0,0,0,0.75);color:#7fff9f;padding:6px 10px;border-radius:6px;font-size:11px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-weight:600;letter-spacing:0.02em;pointer-events:none;box-shadow:0 2px 8px rgba(0,0,0,0.3);";
  badge.textContent = `v26.27.0 · ${BUILD_ID}`;
  // v24: clicking the badge opens the debug log overlay — same as the error
  // banner button, but lets the user check the log even when things went
  // "fine" (e.g. build ran but nothing happened afterward).
  badge.style.pointerEvents = "auto";
  badge.style.cursor = "pointer";
  badge.title = "Click to view debug log — shows live load-balancer state";
  badge.addEventListener("click", () => jnjShowDebugOverlay());
  document.body.appendChild(badge);

  // v26.6: Manual restart button. Sits to the LEFT of the version badge.
  // Only appears after login. When Ashley/Dave feels things are stuck,
  // one tap restarts the Python worker in ~10 seconds. Behaves exactly
  // like Render's dashboard restart button but doesn't require login.
  const unjamBtn = document.createElement("button");
  unjamBtn.id = "unjamBtn";
  unjamBtn.type = "button";
  unjamBtn.textContent = "↻ Restart server";
  unjamBtn.style.cssText = "position:fixed;bottom:8px;right:250px;z-index:9998;background:#7c2d12;color:#fff;padding:6px 12px;border-radius:6px;font-size:11px;font-family:inherit;font-weight:600;border:1px solid #ea580c;box-shadow:0 2px 8px rgba(0,0,0,0.3);cursor:pointer;";
  unjamBtn.title = "Restart the server if things feel stuck. Takes ~10 seconds.";
  unjamBtn.addEventListener("click", async () => {
    if (!confirm("Restart the server?\n\nUse this when a build feels stuck or nothing is happening. The server will restart in ~10 seconds and any in-progress builds will be lost.\n\nAfter it restarts, reload the page.")) return;
    unjamBtn.disabled = true;
    unjamBtn.textContent = "Restarting…";
    unjamBtn.style.background = "#334155";
    try {
      const r = await fetch("/api/unjam?password=" + encodeURIComponent(PASSWORD), { method: "POST" });
      const j = await r.json().catch(() => ({}));
      if (r.ok && j.ok) {
        toast("Server restarting. Reload the page in 10-15 seconds.");
        // Auto-reload after 15 seconds so Ashley doesn't have to remember.
        setTimeout(() => location.reload(), 15000);
      } else {
        toast("Restart failed: " + (j.reason || ("HTTP " + r.status)));
        unjamBtn.disabled = false;
        unjamBtn.textContent = "↻ Restart server";
        unjamBtn.style.background = "#7c2d12";
      }
    } catch (err) {
      // Fetch itself failing usually means the server already went down —
      // that's actually what we want. Reload after a brief wait.
      toast("Server likely restarting. Reloading in 15 seconds…");
      setTimeout(() => location.reload(), 15000);
    }
  });
  document.body.appendChild(unjamBtn);

  // v25.77: live load-balancer indicator. Every 5 seconds we ask the server
  // how many builds each OpenAI key is currently handling, and show it in
  // the corner badge like "v25.77 · A:1 B:0". Makes the two-key routing
  // visible during testing without opening devtools. If polling fails
  // (server down, offline, whatever), the badge silently falls back to
  // just the build ID — no user-facing error.
  const LB_DIAG_URL = "__PORT_5000__".startsWith("__")
    ? "/api/jnj-diag"
    : "__PORT_5000__/api/jnj-diag";
  async function jnjPollLbState() {
    try {
      const r = await fetch(LB_DIAG_URL, { cache: "no-store" });
      if (!r.ok) return;
      const j = await r.json();
      const a = Number(j.key_a_active_builds || 0);
      const b = Number(j.key_b_active_builds || 0);
      const lbOn = Boolean(j.load_balancer_enabled);
      if (j.ai_provider === "perplexity") {
        badge.textContent = `v26.27.0 · Perplexity AI · A:${a}`;
      } else if (lbOn) {
        badge.textContent = `v26.27.0 · OpenAI · A:${a} B:${b}`;
      } else {
        badge.textContent = `v26.27.0 · OpenAI · A:${a} (single key)`;
      }
    } catch {}
  }
  jnjPollLbState();
  setInterval(jnjPollLbState, 5000);
} catch {}

// Health-check URL for warming up the free-tier server before doing real work.
const JNJ_HEALTH_URL = "__PORT_5000__".startsWith("__")
  ? "/api/health"
  : "__PORT_5000__/api/health";

// Wake up the Render Free-tier server before hitting a real endpoint. The
// server spins down after ~15 min of inactivity and takes up to 50s to come
// back — without this, the first Build after a long idle will 502.
// v26.11: browser-side QR pre-scan. Runs in parallel with sheet reading
// and text review. For each photo, downscales to 900px, runs jsQR once
// straight and once rotated 180°, and records whether the DROPNCOPY-DIVIDER
// QR is present. Photos with no QR skip the server entirely at match time.
//
// jsQR is loaded from CDN in index.html; if it failed (offline / CDN block),
// this function no-ops and everything falls back to server-side scanning.
//
// Concurrency is limited to 4 to avoid pegging CPU and blocking the UI.
// Even at 4-wide, ~50ms per photo means 378 photos = ~4-5 seconds total.
async function jnjRunLocalQrPrescan(photoFiles) {
  if (typeof window.jsQR !== "function") {
    jnjLog("QR-PRESCAN-SKIP", "jsQR not loaded (offline?) — falling back to server-only QR");
    return;
  }
  jnjLog("QR-PRESCAN-START", `photos=${photoFiles.length}`);

  const PRESCAN_MAX_DIM = 900;   // downscale for speed; QR is still readable at ~30px
  const PRESCAN_CONCURRENCY = 4;

  // Scan one photo file: returns {has_qr, thumb_data_url}. Never throws.
  const scanOne = async (f) => {
    try {
      const bitmap = await createImageBitmap(f).catch(() => null);
      if (!bitmap) return { has_qr: false, thumb_data_url: "" };
      const scale = Math.min(1, PRESCAN_MAX_DIM / Math.max(bitmap.width, bitmap.height));
      const w = Math.round(bitmap.width * scale);
      const h = Math.round(bitmap.height * scale);
      const canvas = document.createElement("canvas");
      canvas.width = w; canvas.height = h;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(bitmap, 0, 0, w, h);
      bitmap.close && bitmap.close();
      const imageData = ctx.getImageData(0, 0, w, h);
      // Try upright.
      let code = window.jsQR(imageData.data, w, h, { inversionAttempts: "attemptBoth" });
      // Try 180° rotation (phones often shoot cards upside down).
      if (!code || !/DROPNCOPY-DIVIDER/i.test(code.data || "")) {
        // Rotate 180 = flip both axes = reverse pixel array in 4-byte chunks.
        const src = imageData.data;
        const dst = new Uint8ClampedArray(src.length);
        for (let i = 0; i < src.length; i += 4) {
          const j = src.length - 4 - i;
          dst[j] = src[i]; dst[j+1] = src[i+1]; dst[j+2] = src[i+2]; dst[j+3] = src[i+3];
        }
        code = window.jsQR(dst, w, h, { inversionAttempts: "attemptBoth" });
      }
      const hit = !!(code && /DROPNCOPY-DIVIDER/i.test(code.data || ""));
      return { has_qr: hit, thumb_data_url: "" };
    } catch (e) {
      return { has_qr: false, thumb_data_url: "" };
    }
  };

  // Concurrent worker pool.
  let nextIdx = 0;
  const worker = async () => {
    while (true) {
      const idx = nextIdx++;
      if (idx >= photoFiles.length) return;
      const f = photoFiles[idx];
      const result = await scanOne(f);
      window.jnjQrPrescan.set(f.name, result);
    }
  };
  const workers = [];
  for (let w = 0; w < Math.min(PRESCAN_CONCURRENCY, photoFiles.length); w++) {
    workers.push(worker());
  }
  await Promise.all(workers);

  const hits = Array.from(window.jnjQrPrescan.values()).filter(v => v.has_qr).length;
  jnjLog("QR-PRESCAN-FINISHED", `photos=${photoFiles.length}`, `local_qr_hits=${hits}`);
}

async function jnjWarmupServer(statusEl) {
  const started = Date.now();
  let lastErr = null;
  for (let attempt = 1; attempt <= 6; attempt++) {
    try {
      const res = await fetch(JNJ_HEALTH_URL, { method: "GET" });
      if (res.ok) {
        const elapsed = Math.round((Date.now() - started) / 1000);
        if (elapsed > 3 && statusEl) statusEl.textContent = `server woke up in ${elapsed}s…`;
        return;
      }
    } catch (e) { lastErr = e; }
    if (statusEl) statusEl.textContent = `waking up server… (${attempt}/6, this can take up to a minute after idle)`;
    await new Promise(r => setTimeout(r, 8000));
  }
  // Non-fatal — the real call may still work.
  console.warn("warmup exceeded 6 tries:", lastErr);
}

// POST wrapper with a single retry on transient failure (502/504/network).
async function postForJson(url, formData, contextLabel, { retry = true } = {}) {
  const doFetch = async () => fetch(url, { method: "POST", body: formData });
  let res;
  try {
    res = await doFetch();
  } catch (netErr) {
    if (retry) {
      console.warn(`${contextLabel}: retrying after network error —`, netErr.message);
      await new Promise(r => setTimeout(r, 4000));
      try { res = await doFetch(); }
      catch (retryErr) {
        throw new Error(`${contextLabel}: network error (${retryErr.message || "connection lost"}). The server may be waking up — try clicking Build again.`);
      }
    } else {
      throw new Error(`${contextLabel}: network error (${netErr.message || "connection lost"}).`);
    }
  }
  // Auto-retry on 502/503/504 (server waking up or transient proxy issue).
  if (retry && (res.status === 502 || res.status === 503 || res.status === 504)) {
    console.warn(`${contextLabel}: got ${res.status}, retrying in 5s…`);
    await new Promise(r => setTimeout(r, 5000));
    try { res = await doFetch(); } catch (e) {
      throw new Error(`${contextLabel}: server error (${res.status}) then network error on retry (${e.message}).`);
    }
  }
  if (!res.ok) {
    let msg = `${contextLabel}: server error (${res.status})`;
    let bodyText = "";
    try {
      bodyText = await res.text();
      try { const j = JSON.parse(bodyText); msg = `${contextLabel}: ${j.detail || j.error || msg}`; }
      catch { if (bodyText) msg = `${contextLabel}: ${bodyText.slice(0, 400)}`; }
    } catch {}
    console.error(`${contextLabel} failed:`, res.status, bodyText);
    throw new Error(msg);
  }
  try {
    return await res.json();
  } catch (parseErr) {
    console.error(`${contextLabel}: non-JSON response`, parseErr);
    throw new Error(`${contextLabel}: server returned an invalid response.`);
  }
}

async function jnjHandleFiles(input) {
  // v23: accept either a flat file[] (legacy drop of a folder) or a
  // {sheets, photos} struct from the staged UI. The struct path is preferred
  // because it removes all sheet-vs-photo guessing.
  let sheets, photos;
  if (input && !Array.isArray(input) && input.sheets && input.photos) {
    sheets = [...input.sheets];
    photos = [...input.photos];
  } else {
    // Legacy path: split by PDF-ness, then fall back to filename/size heuristics.
    const files = Array.isArray(input) ? input : Array.from(input || []);
    if (!files.length) return;
    if (files.length < 2) {
      toast("Drop the sheet + at least one photo together.");
      return;
    }
    sheets = [];
    photos = [];
    for (const f of files) {
      const name = (f.name || "").toLowerCase();
      const isPdf = name.endsWith(".pdf") || f.type === "application/pdf";
      if (isPdf) sheets.push(f);
      else photos.push(f);
    }
    if (sheets.length === 0) {
      for (let i = photos.length - 1; i >= 0; i--) {
        const n = (photos[i].name || "").toLowerCase();
        if (/(sheet|intake)/.test(n) || n.startsWith("file")) {
          sheets.unshift(photos.splice(i, 1)[0]);
        }
      }
    }
    if (sheets.length === 0 && photos.length > 1) {
      photos.sort((a, b) => a.size - b.size);
      sheets.push(photos.shift());
    }
    if (sheets.length === 0) {
      jnjShowErrorBanner("Couldn't identify a sheet in the upload. Please add the intake sheet as a PDF or a clear photo.");
      return;
    }
  }

  if (sheets.length === 0 || photos.length === 0) {
    jnjShowErrorBanner("Need at least 1 sheet and 1 item photo to build.");
    return;
  }

  // v26.11: BACKGROUND PRE-SCAN. Kick off browser-side QR detection on
  // every photo NOW, in parallel with sheet-reading and text-review.
  // Results land in jnjQrPrescan. When photo matching starts, we skip
  // server calls for confirmed non-dividers.
  window.jnjQrPrescan = new Map();  // filename -> {has_qr: bool, thumb_data_url: str}
  window.jnjQrPrescanPromise = jnjRunLocalQrPrescan(photos).catch(err => {
    jnjLog("QR-PRESCAN-ERR", err && err.message);
  });

  jnjRestorePrefs();

  processingTray.classList.remove("hidden");
  processingList.innerHTML = "";
  const li = document.createElement("li");
  li.innerHTML = `<span class="spinner"></span><span class="name">BNB Sale Builder</span><span class="status">reading sheet…</span>`;
  processingList.appendChild(li);
  const statusEl = li.querySelector(".status");

  try {
    // ---------- Step 0: wake up the server if it's cold ----------
    // Render Free tier sleeps after 15 min idle. First real request can take
    // up to 50s to wake it. Ping /api/health first so the real call is fast.
    statusEl.textContent = "checking server…";
    await jnjWarmupServer(statusEl);

    // ---------- Step 1: transcribe ALL sheets (in parallel) ----------
    // v21: each sheet contributes its own items + its own boxed seller #.
    // Every item is tagged with sheet_seller_num so the CSV builder can put
    // the right ID on each row.
    statusEl.textContent = sheets.length > 1 ? `reading ${sheets.length} sheets…` : "reading sheet…";
    // v25.13: helper that turns ONE page of transcription output (with its
    // own seller_groups) into a stamped list of items. Used both for single-
    // image uploads and for each PAGE of a multi-page PDF.
    const stampPage = (pageObj, virtualSheetIdx, filename, totalSheets) => {
      const sellerNum = (pageObj.seller_number || "").trim();
      let sellerGroups = Array.isArray(pageObj.seller_groups) ? pageObj.seller_groups.slice() : [];
      if (!sellerGroups.length && sellerNum) {
        sellerGroups = [{ seller_num: sellerNum, first_item_num: "" }];
      }
      if (sellerGroups.length) {
        sellerGroups[0] = { ...sellerGroups[0], first_item_num: "" };
      }
      jnjLog("SHEET-RESULT", `sheet=${virtualSheetIdx + 1}/${totalSheets}`, `filename=${filename}`, `seller_number=${JSON.stringify(pageObj.seller_number)}`, `groups=${JSON.stringify(sellerGroups)}`, `items=${(pageObj.items || []).length}`);

      const rawItems = pageObj.items || [];
      const normItem = (v) => String(v || "").replace(/[^A-Za-z0-9]/g, "").toLowerCase();
      const asInt = (s) => {
        const m = /^([0-9]+)/.exec(String(s || ""));
        return m ? parseInt(m[1], 10) : NaN;
      };
      let groupIdx = sellerGroups.length > 0 ? 0 : -1;
      const itemsFromSheet = rawItems.map((it) => {
        const itemNum = normItem(it.item_num || it.LotNumber || it.lot_number || "");
        const itemInt = asInt(itemNum);
        while (groupIdx + 1 < sellerGroups.length) {
          const boundary = normItem(sellerGroups[groupIdx + 1].first_item_num);
          const boundaryInt = asInt(boundary);
          const exactMatch = boundary && itemNum === boundary;
          const numericPassed = !isNaN(itemInt) && !isNaN(boundaryInt) && itemInt >= boundaryInt;
          if (exactMatch || numericPassed) {
            groupIdx += 1;
          } else {
            break;
          }
        }
        const activeSeller = groupIdx >= 0 ? sellerGroups[groupIdx].seller_num : (sellerNum || "");
        return {
          ...it,
          sheet_seller_num: activeSeller,
          sheet_index: virtualSheetIdx,
        };
      });
      jnjLog("SHEET-STAMP", `sheet=${virtualSheetIdx + 1}`, `groups=${sellerGroups.length}`, `stamped=${itemsFromSheet.map(i => `${(i.item_num||"").toString().slice(0,6)}=${i.sheet_seller_num}`).join(",")}`);
      return { items: itemsFromSheet, seller_number: sellerNum, seller_groups: sellerGroups, filename };
    };

    // v25.13: first pass — POST each uploaded sheet-file to the backend.
    // Response may include a `pages` array (multi-page PDF). We do the flatten
    // in a second pass so numbering stays sequential across files+pages.
    const rawSheetResponses = await Promise.all(sheets.map(async (sheetFile, sIdx) => {
      const sheetFd = new FormData();
      sheetFd.append("sheet", sheetFile);
      const sd = await postForJson(JNJ_BUILD_SHEET_URL, sheetFd, `Sheet ${sIdx + 1}/${sheets.length}`);
      return { sd, sheetFile };
    }));

    // Second pass: flatten each file into 1+ virtual sheets and stamp them.
    // Count total virtual sheets first so the log shows accurate "sheet=N/M".
    let totalVirtualSheets = 0;
    for (const { sd } of rawSheetResponses) {
      if (Array.isArray(sd.pages) && sd.pages.length) {
        totalVirtualSheets += sd.pages.length;
      } else {
        totalVirtualSheets += 1;
      }
    }
    const sheetResults = [];
    let virtualIdx = 0;
    let sheetFileIdx = -1;
    for (const { sd, sheetFile } of rawSheetResponses) {
      sheetFileIdx += 1;
      const thisFileIdx = sheetFileIdx;
      const pages = Array.isArray(sd.pages) && sd.pages.length
        ? sd.pages
        : [{ items: sd.items || [], seller_number: sd.seller_number || "", seller_groups: sd.seller_groups || [] }];
      pages.forEach((pageObj, pageIdx) => {
        const label = pages.length > 1 ? `${sheetFile.name} p${pageIdx + 1}` : sheetFile.name;
        const stamped = stampPage(pageObj, virtualIdx, label, totalVirtualSheets);
        // v26.22.0: remember which uploaded sheet file each row came from so
        // the AI mistake check can compare it to the right handwriting.
        (stamped.items || []).forEach(i => { i._sheet_file_idx = thisFileIdx; });
        sheetResults.push(stamped);
        virtualIdx += 1;
      });
    }

    // Flatten items across all sheets, preserving order (sheet 1's items first, etc.).
    const items = [];
    const sellerNums = [];
    for (const r of sheetResults) {
      items.push(...r.items);
      for (const g of (r.seller_groups || [])) {
        if (g.seller_num) sellerNums.push(g.seller_num);
      }
    }
    if (!items.length) throw new Error("Sheets transcribed but no item rows were parsed.");

    // v25.73: assign each item a synthetic UNIQUE key. Prior to this, we
    // indexed itemPhotos by item_num, which silently collapsed items when
    // two sheets happened to have overlapping lot numbers (e.g., two sellers
    // both listed lot 1267). Photos meant for the second item ended up
    // duplicated onto the first. `_row_key` is the item's canonical ID
    // used ONLY for internal lookups; item_num is still what the user sees
    // and what appears on the CSV.
    items.forEach((it, idx) => {
      it._row_key = `row${idx}`;
    });
    // Warn if we detected duplicate item_nums so Ashley can spot it.
    const _dupCheck = new Map();
    let _dupCount = 0;
    for (const it of items) {
      const k = String(it.item_num || "");
      if (!k) continue;
      if (_dupCheck.has(k)) _dupCount++;
      _dupCheck.set(k, (_dupCheck.get(k) || 0) + 1);
    }
    if (_dupCount > 0) {
      const dupNums = [...(_dupCheck.entries())].filter(([_, n]) => n > 1).map(([k, n]) => `${k}×${n}`);
      jnjLog("DUPLICATE-ITEM-NUMS", `Found ${_dupCount} items whose lot # is shared with another item on this sale. Photos will be kept separate via _row_key. Duplicates: ${dupNums.join(", ")}`);
    }

    // Auto-fill Seller ID with the FIRST detected number (display fallback
    // for items whose sheet produced no boxed # at all). Each item's own
    // sheet_seller_num is what actually goes on its CSV row.
    if (sellerNums.length > 0) {
      jnjSellerId.value = sellerNums[0];
      jnjSavePrefs();
      const uniq = [...new Set(sellerNums)];
      if (uniq.length === 1) {
        toast(`Detected seller # ${uniq[0]} across your sheet${sheets.length > 1 ? "s" : ""}.`);
      } else {
        toast(`Detected ${uniq.length} seller #s: ${uniq.join(", ")}`);
      }
    }

    statusEl.textContent = `sheets done — ${items.length} items across ${sheets.length} sheet${sheets.length > 1 ? "s" : ""}${sellerNums.length ? `, sellers ${[...new Set(sellerNums)].join(", ")}` : ""}.`;

    // ---------- Step 1.5 (v26): TEXT REVIEW pause point ----------
    // Before we spend time matching photos, let Dave / Kim eyeball the
    // AI-typed listings and fix any wrap-line splits, spellings, or
    // wrong lot numbers. This is the single biggest error-prevention
    // improvement we can make — catches spellings (SANDLES → SANDALS)
    // and wrap-line bugs (5435 1899 BLACK EAGLE → continuation absorbed)
    // BEFORE they become photos-attached-to-wrong-lot problems.
    //
    // openTextReviewModal returns a Promise that resolves with the
    // (possibly edited) items array. If Dave hits Cancel, it rejects
    // and we abort the whole build.
    // v26.4: Before opening the review modal, inherit seller # down.
    // If the AI misses a boxed seller mark in the middle of a sheet, the
    // AI leaves that row blank — but the item still belongs to whichever
    // seller was active most recently. So we walk each sheet, and for any
    // row with a blank seller, fill from the previous non-blank row on the
    // SAME sheet. Never carry across sheet boundaries.
    {
      const bySheet = new Map();
      for (const it of items) {
        const k = (it.sheet_index !== undefined) ? it.sheet_index : 0;
        if (!bySheet.has(k)) bySheet.set(k, []);
        bySheet.get(k).push(it);
      }
      let filled = 0;
      for (const [sheetIdx, rows] of bySheet) {
        let lastSeller = "";
        for (const r of rows) {
          const cur = (r.sheet_seller_num || "").toString().trim();
          if (cur) {
            lastSeller = cur;
          } else if (lastSeller) {
            r.sheet_seller_num = lastSeller;
            filled += 1;
          }
        }
      }
      if (filled) jnjLog("SELLER-FILL", `filled ${filled} blank seller cells by carrying down`);
    }

    statusEl.textContent = "waiting for text review…";
    let reviewedItems;
    try {
      reviewedItems = await openTextReviewModal(items);
    } catch (cancelErr) {
      // Dave cancelled from the review modal — abort cleanly.
      processingTray.classList.add("hidden");
      processingList.innerHTML = "";
      toast("Build cancelled from text review.");
      return;
    }
    // Splice reviewed items back over the raw items (mutate in place
    // preserving _row_key so downstream logic keeps working). If Dave
    // added rows via Split, they already have new _row_keys. If Dave
    // merged rows, the merged-away rows were removed.
    items.length = 0;
    for (const it of reviewedItems) items.push(it);
    if (!items.length) {
      throw new Error("No items left after review — nothing to build.");
    }
    // v26.11: WAIT for background pre-scan to finish before matching.
    // If it finished during review (usually), this returns instantly.
    // If review was fast, we might wait a few seconds here — still
    // faster than uploading everything serially.
    if (window.jnjQrPrescanPromise) {
      const preScanStart = Date.now();
      statusEl.textContent = `waiting for local QR pre-scan…`;
      await window.jnjQrPrescanPromise;
      const waited = Math.round((Date.now() - preScanStart) / 1000);
      const hits = Array.from(window.jnjQrPrescan.values()).filter(v => v.has_qr).length;
      jnjLog("QR-PRESCAN-DONE", `photos=${photos.length}`, `local_qr_hits=${hits}`, `waited=${waited}s`);
    }

    statusEl.textContent = `review complete — ${items.length} items. Matching ${photos.length} photos…`;

    // v26.10.1: THE fix that was missing all along. Sort photos by
    // filename (natural sort so IMG_0349 < IMG_0361 < IMG_0433 works
    // correctly regardless of digit count) BEFORE batching. Kim shoots
    // in order: divider → lot photos → divider → lot photos … and the
    // filenames come out sequential (IMG_0344, IMG_0345, ...). But the
    // v26.14.1: PUT THE SORT BACK. v26.14 removal was based on the wrong
    // assumption — the browser DOES scramble files on large multi-photo
    // drops even when they're all named 001, 002, 003 in sequence. Confirmed
    // in FILE-47 test log: photo 018 arrived before photo 001. The camera
    // saves files in order, but Chrome hands us the File objects in whatever
    // order the OS filesystem read them, which is NOT numeric on big drops.
    // Sorting by filename restores true shot order.
    photos.sort((a, b) => (a.name || "").localeCompare(b.name || "", undefined, { numeric: true, sensitivity: "base" }));
    jnjLog("PHOTO-ORDER", `Sorted ${photos.length} photos by filename. First:`, photos[0]?.name, "Last:", photos[photos.length-1]?.name);

    // v26.11.1: REVERTED the client-side skip-the-server fast-path. jsQR
    // in the browser missed too many real QR cards in v26.11 testing
    // (angled shots, glare, tight crops) — those photos got skipped
    // locally as 'no QR' and never reached the server WeChat detector,
    // so dividers were missed and every photo piled onto item 1.
    // Server-side WeChat is much stronger than jsQR; only IT gets to say
    // 'no QR here.' The browser pre-scan (window.jnjQrPrescan) is still
    // running in the background but is currently informational only.
    //
    // Every photo is uploaded to the server as before.
    const photosToUpload = photos;
    const synthesizeLocalResponses = async () => [];  // no-op for now

    // ---------- Step 2: process photos in batches, in parallel ----------
    // Batch size 8 with concurrency 3 means we're running 24 photos through
    // OpenAI simultaneously, which is well under any rate limit and dramatically
    // faster than the old sequential 3-at-a-time approach.
    const batches = [];
    for (let i = 0; i < photosToUpload.length; i += JNJ_PHOTO_BATCH_SIZE) {
      batches.push(photosToUpload.slice(i, i + JNJ_PHOTO_BATCH_SIZE));
    }
    const itemsJson = JSON.stringify(items);
    const results = new Array(batches.length); // Store by index to preserve order.
    let completedBatches = 0;

    // v25.72: wrap each batch in a client-side retry loop that shows a
    // visible "OpenAI slow, retrying…" status. When OpenAI is flaky, the
    // server-side _openai_with_retry may still exhaust its 8 attempts and
    // return a 500; this catches that and retries the whole batch up to 3
    // more times with a growing pause. Total worst-case: server 8 retries
    // + client 3 retries = ~11 attempts before we give up on a batch.
    const CLIENT_BATCH_RETRIES = 3;

    // v26.12: Shrink each photo to a small JPEG (~1200px longest edge,
    // quality 0.72) BEFORE upload. WeChat QR detection and thumbnail
    // generation don't need the full 4K original — they work perfectly
    // on a 1200px copy. This cuts upload bytes by roughly 8× with no
    // effect on match accuracy.
    //
    // SAFETY: the original File in `photos` is NEVER mutated. We only
    // build a compressed Blob for upload. The Download ZIP path uses
    // the original files from `photos`, so bidders still see full-quality
    // pictures on the auction site.
    //
    // If compression fails for any reason (createImageBitmap unsupported,
    // out of memory, weird file format), we fall back to uploading the
    // original file for THAT photo. Never breaks the build.
    const jnjCompressForUpload = async (file) => {
      try {
        // Skip if already small — no point re-encoding a 200KB file.
        if (file.size < 400 * 1024) return file;
        const bmp = await createImageBitmap(file);
        const maxEdge = 1200;
        const scale = Math.min(1, maxEdge / Math.max(bmp.width, bmp.height));
        const w = Math.max(1, Math.round(bmp.width * scale));
        const h = Math.max(1, Math.round(bmp.height * scale));
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(bmp, 0, 0, w, h);
        if (bmp.close) bmp.close();
        const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", 0.72));
        if (!blob || blob.size === 0) return file;  // fallback
        // Wrap in a File so the filename is preserved on the server side.
        return new File([blob], file.name, { type: "image/jpeg" });
      } catch (e) {
        jnjLog("COMPRESS-FAIL", `${file.name}:`, e.message || e);
        return file;  // graceful fallback — upload the original
      }
    };

    const runBatch = async (batchIdx) => {
      const label = `Photo batch ${batchIdx + 1}/${batches.length}`;
      let lastErr = null;
      for (let attempt = 1; attempt <= CLIENT_BATCH_RETRIES + 1; attempt++) {
        try {
          const fd = new FormData();
          // v26.12: compress each photo in parallel before uploading.
          const compressed = await Promise.all(
            batches[batchIdx].map(p => jnjCompressForUpload(p))
          );
          let origBytes = 0, sentBytes = 0;
          for (let i = 0; i < batches[batchIdx].length; i++) {
            origBytes += batches[batchIdx][i].size;
            sentBytes += compressed[i].size;
            fd.append("photos", compressed[i]);
          }
          jnjLog("UPLOAD-COMPRESS", `batch ${batchIdx + 1}: ${(origBytes/1024/1024).toFixed(1)}MB → ${(sentBytes/1024/1024).toFixed(1)}MB (${((1-sentBytes/origBytes)*100).toFixed(0)}% smaller)`);
          fd.append("items_json", itemsJson);
          const batchData = await postForJson(JNJ_MATCH_PHOTOS_URL, fd, label);
          results[batchIdx] = batchData.photos || [];
          completedBatches++;
          statusEl.textContent = `matching photos… ${completedBatches} of ${batches.length} batches done`;
          return;
        } catch (err) {
          lastErr = err;
          if (attempt > CLIENT_BATCH_RETRIES) break;
          const waitSec = attempt * 10; // 10s, 20s, 30s
          statusEl.textContent = `OpenAI slow — retrying batch ${batchIdx + 1}/${batches.length} in ${waitSec}s (attempt ${attempt + 1} of ${CLIENT_BATCH_RETRIES + 1})…`;
          console.warn(`${label} failed on attempt ${attempt}/${CLIENT_BATCH_RETRIES + 1}; retrying in ${waitSec}s. Error:`, err.message);
          await new Promise(r => setTimeout(r, waitSec * 1000));
        }
      }
      throw lastErr;
    };

    // Run batches with a concurrency limit — keeps at most JNJ_PHOTO_CONCURRENCY
    // requests in flight at any time. Simpler than a full pool implementation:
    // we start N workers that each pull the next available batch index.
    let nextBatch = 0;
    const worker = async () => {
      while (true) {
        const idx = nextBatch++;
        if (idx >= batches.length) return;
        await runBatch(idx);
      }
    };
    const workers = [];
    for (let w = 0; w < Math.min(JNJ_PHOTO_CONCURRENCY, batches.length); w++) {
      workers.push(worker());
    }
    await Promise.all(workers);

    // v26.11: build a lookup of ALL responses (server + local synthetic),
    // then reorder by the sorted `photos` array so the cursor-walk still
    // processes them in true shot order.
    const responseByFilename = new Map();
    for (const batchResults of results) {
      if (!batchResults) continue;
      for (const p of batchResults) responseByFilename.set(p.filename, p);
    }
    const syntheticResponses = await synthesizeLocalResponses();
    for (const p of syntheticResponses) responseByFilename.set(p.filename, p);

    const allPhotoInfos = [];
    for (const f of photos) {
      const p = responseByFilename.get(f.name);
      if (!p) {
        jnjLog("QR-FAST-PATH-MISS", `No response for ${f.name} — skipping`);
        continue;
      }
      p.id = `p${allPhotoInfos.length}`;
      allPhotoInfos.push(p);
    }

    statusEl.textContent = `done — ${items.length} items, ${allPhotoInfos.length} photos`;
    li.querySelector(".spinner").outerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="color: var(--success); flex-shrink:0;"><polyline points="20 6 9 17 4 12"/></svg>`;
    setTimeout(() => { processingList.innerHTML = ""; processingTray.classList.add("hidden"); }, 2500);

    // ---------- Step 3: order-based fill (scene-change detection) ----------
    // Dave shoots in sheet order but photo counts per item are wildly uneven
    // (1 to 20 photos per item). Tags are rarely visible. So we detect where
    // one item ends and the next begins by comparing perceptual hashes
    // (dhashes) of consecutive photos: consecutive photos of the SAME item
    // have similar dhashes; a big Hamming-distance jump means Dave moved to a
    // new item, so we advance the cursor.
    //
    // Verified with 5 scenarios (see test_order_match.py):
    //   - 5/2/3/1/4 photos across 5 items      → all correct
    //   - 20/1/1 extreme uneven               → all correct
    //   - 1 photo per item                     → all correct
    //   - tag anchor skips an item             → tag wins, following photos follow
    //   - only one item photographed           → no false scene changes
    // v25.73: use _row_key (unique per item) instead of item_num so that
    // sales with duplicate lot #s across sheets don't collapse together.
    const rowKeyByIndex = items.map(i => i._row_key);
    const itemNumByIndex = items.map(i => i.item_num); // still used for display/CSV
    const indexByRowKey = new Map(items.map((i, idx) => [i._row_key, idx]));

    // Hamming distance between two 16-char hex (64-bit) dhashes.
    function hammingDist(h1, h2) {
      if (!h1 || !h2 || h1.length !== h2.length) return 32;
      // Split 16-char hex into two 8-char halves so we can use 32-bit XOR
      // (JavaScript bitwise ops are 32-bit).
      let d = 0;
      for (let k = 0; k < h1.length; k += 8) {
        const a = parseInt(h1.slice(k, k + 8), 16) >>> 0;
        const b = parseInt(h2.slice(k, k + 8), 16) >>> 0;
        let x = a ^ b;
        // popcount
        x = x - ((x >>> 1) & 0x55555555);
        x = (x & 0x33333333) + ((x >>> 2) & 0x33333333);
        x = (x + (x >>> 4)) & 0x0f0f0f0f;
        d += (x * 0x01010101) >>> 24;
      }
      return d;
    }

    // v19 pass 2: for every photo the AI marked "maybe" (ambiguous close-up),
    // pull the base64 thumbs of the closest 2 confirmed "yes" neighbors and
    // ask the AI to decide — is the maybe a close-up detail of the same item,
    // or a real divider photo?
    async function resolveMaybe(idx) {
      const p = allPhotoInfos[idx];
      if (!p || p.first_pass !== "maybe" || !p.ai_thumb_b64) return;
      // Look outward from idx to gather up to 3 nearest 'yes' neighbors.
      const neighborThumbs = [];
      let step = 1;
      while (neighborThumbs.length < 3 && step < allPhotoInfos.length) {
        for (const j of [idx - step, idx + step]) {
          if (j < 0 || j >= allPhotoInfos.length) continue;
          const q = allPhotoInfos[j];
          if (!q || q.first_pass !== "yes") continue;
          if (!q.thumb_data_url) continue;
          // Extract raw base64 from the data URL prefix.
          const b64 = q.thumb_data_url.replace(/^data:image\/jpeg;base64,/, "");
          neighborThumbs.push(b64);
          if (neighborThumbs.length >= 3) break;
        }
        step += 1;
      }
      // No confirmed neighbors? Keep the photo (safer than dropping it).
      if (neighborThumbs.length === 0) {
        p.is_blank = false;
        return;
      }
      try {
        const fd = new FormData();
        fd.append("subject_b64", p.ai_thumb_b64);
        fd.append("neighbor_b64s_json", JSON.stringify(neighborThumbs));
        const url = "__PORT_5000__".startsWith("__")
          ? "/api/jnj-resolve-maybe"
          : "__PORT_5000__/api/jnj-resolve-maybe";
        // v25.5: hard 12s timeout per photo so a slow OpenAI call can't
        // stall the whole build. Safe default on abort = keep the photo.
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 12000);
        const res = await fetch(url, { method: "POST", body: fd, signal: controller.signal });
        clearTimeout(timer);
        const j = await res.json();
        p.is_blank = !j.is_item;
        jnjLog("MAYBE-RESOLVED", `filename=${p.filename}`, `neighbors=${neighborThumbs.length}`, `verdict=${j.is_item ? "item" : "blank"}`);
      } catch (e) {
        console.warn("resolve-maybe failed for", p.filename, e && e.message);
        p.is_blank = false;  // safe default — keep the photo
        jnjLog("MAYBE-FAILED", `filename=${p.filename}`, `reason=${e && e.message}`);
      }
      // Free memory — don't need the b64 anymore.
      p.ai_thumb_b64 = "";
    }

    const maybeIndices = [];
    for (let i = 0; i < allPhotoInfos.length; i++) {
      if (allPhotoInfos[i].first_pass === "maybe") maybeIndices.push(i);
    }
    if (maybeIndices.length > 0) {
      statusEl.textContent = `resolving ${maybeIndices.length} close-up photo${maybeIndices.length === 1 ? "" : "s"}…`;
      // Run 3 at a time so we don't hammer OpenAI.
      const CONC = 3;
      for (let i = 0; i < maybeIndices.length; i += CONC) {
        await Promise.all(maybeIndices.slice(i, i + CONC).map(resolveMaybe));
      }
    }

    // v25.48: QR-ONLY divider picking. All the old pixel-scoring and
    // AI-classification logic has been retired — dividers are declared
    // EXCLUSIVELY by the printed DROPNCOPY-DIVIDER QR card. If Dave
    // doesn't shoot a card between two items, they collapse into one.
    // If he shoots too many cards, all of them are treated as dividers.
    // This is exactly the behavior Ashley asked for: no guesswork, no
    // false positives from dark items, no fighting with faint watermarks.
    const dividerSet = new Set();
    const qrFiles = [];
    const missingField = [];
    for (let i = 0; i < allPhotoInfos.length; i++) {
      const p = allPhotoInfos[i];
      if (typeof p.has_divider_qr === "undefined") missingField.push(p);
      if (p.has_divider_qr === true) {
        dividerSet.add(i);
        qrFiles.push(p.filename);
      }
    }
    jnjLog("QR-DETECT-v48", `qr_dividers=${dividerSet.size}`, `expected~=${Math.max(0, items.length - 1)}`, `files=[${qrFiles.join(", ")}]`);
    if (missingField.length > 0) {
      // Backend didn't return has_divider_qr on some responses — either
      // an older backend build or a batch response missing the field.
      // These photos will be treated as items, not dividers.
      jnjLog("QR-DETECT-WARN", `${missingField.length} photos missing has_divider_qr field (backend may be out of date). Files: [${missingField.slice(0, 5).map(p => p.filename).join(", ")}${missingField.length > 5 ? ", ..." : ""}]`);
    }

    // v26.26.0: photos that might be a card but whose QR did not scan.
    // The AI looks at each one with the photos next to it and the lot
    // descriptions. Only very sure answers become divider cards.
    let aiCards = [];
    try {
      aiCards = await bnbAiLookAtCards(allPhotoInfos, items, dividerSet, photos, statusEl);
    } catch (e) {
      jnjLog("AI-CARD-ERROR", e && e.message);
    }

    // Now the cursor walk uses dividerSet instead of is_blank.
    // v25.6: still collapses consecutive dividers and only advances if the
    // current item has already received at least one photo, so a leading
    // divider doesn't skip item 1.
    let cursor = 0;
    let blanksSeen = 0;
    let currentItemGotPhoto = false;
    const walkTrace = [];
    for (let i = 0; i < allPhotoInfos.length; i++) {
      const p = allPhotoInfos[i];
      const isPickedDivider = dividerSet.has(i);
      if (isPickedDivider) {
        blanksSeen += 1;
        if (currentItemGotPhoto && cursor + 1 < items.length) {
          cursor += 1;
          currentItemGotPhoto = false;
          walkTrace.push(`${p.filename}=DIV→item${cursor+1}`);
        } else {
          walkTrace.push(`${p.filename}=DIV-skip`);
        }
        p.item_num_match = "";
        p.match_kind = "blank";
        continue;
      }
      if (p.match_kind === "none") {
        // v25.73: also stamp the unique _row_key so we can bucket photos
        // even when two items share the same item_num.
        p.item_num_match = itemNumByIndex[cursor] || "";
        p.row_key_match = rowKeyByIndex[cursor] || "";
        p.match_kind = p.item_num_match ? "order" : "none";
        p._walk_idx = cursor;  // v26.24.0: used only by the missing-divider fill
        currentItemGotPhoto = true;
        walkTrace.push(`${p.filename}→${p.item_num_match || "?"}`);
      }
    }
    jnjLog("CURSOR-WALK", `photos=${allPhotoInfos.length}`, `dividers_picked=${dividerSet.size}`, `final_cursor=${cursor}`, `total_items=${items.length}`);
    jnjLog("CURSOR-TRACE", walkTrace.join(" | "));

    // v25.30: reverted v25.29's AI verification pass. Ashley confirmed the
    // photos ARE in order and the black dividers ARE the source of truth
    // — so any "reassign to next item" move by the AI would ACTIVELY BREAK
    // correct assignments. The right fix is making divider detection
    // more accurate (v25.30 server.py: tightened is_divider_photo to
    // require all 3 signals — low mean + low stddev + low edge_mean —
    // to fire) so we detect exactly 50 dividers, not 57.

    // Wire everything back into local state so the preview UI can render it.
    // v25: was `[sheet, ...photos]` (singular sheet from pre-v23) — v23 renamed to
    // `sheets` (array) but this line was missed, causing a ReferenceError at the
    // very end of the build after all photos matched. Now uses the sheets array.
    // v25.19: server may return a filename with a folder prefix (e.g.
    // "2026-08-21 TEST/TEST 001.JPG") even though the original File object
    // only has the leaf name ("TEST 001.JPG"). Index by BOTH the full name
    // and the leaf so the lookup always finds the File. Case-insensitive
    // as a final safety net.
    const filesByName = new Map();
    for (const f of [...sheets, ...photos]) {
      if (!f || !f.name) continue;
      filesByName.set(f.name, f);
      filesByName.set(f.name.toLowerCase(), f);
      const leaf = f.name.split("/").pop();
      if (leaf && leaf !== f.name) {
        filesByName.set(leaf, f);
        filesByName.set(leaf.toLowerCase(), f);
      }
    }
    function lookupFile(name) {
      if (!name) return null;
      let hit = filesByName.get(name);
      if (hit) return hit;
      hit = filesByName.get(name.toLowerCase());
      if (hit) return hit;
      const leaf = name.split("/").pop();
      if (leaf && leaf !== name) {
        hit = filesByName.get(leaf) || filesByName.get(leaf.toLowerCase());
        if (hit) return hit;
      }
      return null;
    }
    // v26.24.0: only when divider cards are missing (fewer photo groups
    // than lots), let the AI find where the missing lots start.
    let gapFill = null;
    try {
      for (const it of items) delete it._ai_split;
      gapFill = await bnbFillMissingDividers(allPhotoInfos, items, lookupFile, itemNumByIndex, rowKeyByIndex, statusEl);
    } catch (e) {
      jnjLog("GAP-FILL-ERROR", e && e.message);
    }
    // v26.26.0: orange note on the lot that starts after each AI card.
    for (const it of items) delete it._ai_card_note;
    for (const c of aiCards) {
      for (let j = c.index + 1; j < allPhotoInfos.length; j++) {
        const q = allPhotoInfos[j];
        const idx = typeof q._final_idx === "number" ? q._final_idx : q._walk_idx;
        if (typeof idx !== "number" || dividerSet.has(j)) continue;
        const it = items[idx];
        if (it) {
          it._ai_card_note = it._ai_card_note || [];
          it._ai_card_note.push(`The QR code on photo ${c.filename} did not scan, so the AI looked at it and the photos next to it and decided it is a divider card${c.reason ? ` (${c.reason})` : ""}. Check that this lot starts in the right place.`);
        }
        break;
      }
    }
    const photoMap = new Map();
    let fileMissCount = 0;
    for (const p of allPhotoInfos) {
      const fileHit = lookupFile(p.filename);
      if (!fileHit) fileMissCount++;
      photoMap.set(p.filename, {
        id: p.id,
        file: fileHit || null,
        thumb: p.thumb_data_url,
        tag_read: p.tag_read,
        description_read: p.description_read,
        item_num_match: p.item_num_match,
        // v25.73: carry the unique row key so bucketing survives duplicate item_nums.
        row_key_match: p.row_key_match || "",
        match_kind: p.match_kind,
        dhash: p.dhash || "",
        is_blank: p.is_blank || false,
      });
    }
    if (fileMissCount > 0) {
      jnjLog("FILE-LOOKUP-MISS", `${fileMissCount} of ${allPhotoInfos.length} photos could not resolve to a File object; first few names:`, allPhotoInfos.slice(0, 5).map(p => p.filename).join(" | "));
    }
    // v25.73: key by _row_key (unique) instead of item_num (may repeat).
    // Downstream code that reads jnjState.itemPhotos[itemNum] is updated
    // below to use the item object's _row_key instead.
    const itemPhotos = {};
    const unmatched = [];
    const blanks = [];
    for (const it of items) itemPhotos[it._row_key] = [];
    // Iterate in original upload order so the item-cards list photos in the
    // sequence Dave took them.
    for (const p of allPhotoInfos) {
      const info = photoMap.get(p.filename);
      if (!info) continue;
      if (info.match_kind === "blank") {
        // Blank divider — not assigned, not unmatched, just tracked so we
        // can show a count/toast to the user.
        blanks.push(p.filename);
      } else if (info.row_key_match && itemPhotos[info.row_key_match]) {
        itemPhotos[info.row_key_match].push(p.filename);
      } else {
        unmatched.push(p.filename);
      }
    }
    if (blanks.length > 0) {
      toast(`Detected ${blanks.length} blank divider${blanks.length===1?"":"s"} — split items accordingly.`);
    }
    if (gapFill) {
      const msg = gapFill.used
        ? `${gapFill.missing} divider card${gapFill.missing === 1 ? " was" : "s were"} missing. The AI split ${gapFill.used} spot${gapFill.used === 1 ? "" : "s"} and marked those lots in orange - check them.`
          + (gapFill.left > 0 ? ` It could not find ${gapFill.left} more, so the last ${gapFill.left} lot${gapFill.left === 1 ? " has" : "s have"} no photos. Drag photos to fix.` : "")
        : `${gapFill.missing} divider card${gapFill.missing === 1 ? " is" : "s are"} missing and the AI could not tell where. The last ${gapFill.missing} lot${gapFill.missing === 1 ? " has" : "s have"} no photos - drag photos to fix.`;
      const where = (gapFill.spots && gapFill.spots.length)
        ? " Split between: " + gapFill.spots.join("; ") + "."
        : "";
      jnjShowPhotoNotice(msg + where);
    }

    jnjState = { items, photos: photoMap, itemPhotos, unmatched, sheetFiles: [...sheets], aiMissing: [] };
    jnjLog("BUILD-COMPLETE", `items=${items.length}`, `photos=${photoMap.size}`, `unmatched=${unmatched.length}`);
    jnjRenderPreview();
    // v26.22.0: start the AI mistake check in the background. It only adds
    // notes; it never changes, removes or moves rows or photos.
    bnbRunAiCheck();
    // v24: verify preview actually became visible — if it didn't, something is
    // hiding it. Log and force it visible.
    setTimeout(() => {
      const isHidden = jnjPreview.classList.contains("hidden");
      const style = window.getComputedStyle(jnjPreview);
      jnjLog("PREVIEW-CHECK", `hidden=${isHidden}`, `display=${style.display}`, `visibility=${style.visibility}`, `offsetHeight=${jnjPreview.offsetHeight}`);
      if (isHidden || style.display === "none") {
        jnjLog("PREVIEW-FORCE", "preview was hidden after build — forcing visible");
        jnjPreview.classList.remove("hidden");
        jnjPreview.style.display = "";
      }
      // Scroll into view so the user can see it.
      try { jnjPreview.scrollIntoView({ behavior: "smooth", block: "start" }); } catch {}
    }, 100);
  } catch (err) {
    console.error("JnJ build error:", err);
    statusEl.textContent = err.message || "failed";
    li.classList.add("error");
    li.querySelector(".spinner").outerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="color: var(--danger); flex-shrink:0;"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;
    jnjShowErrorBanner(err.message || "Something went wrong. Please try again.");
  }
}

// v24: Persistent error banner — never auto-dismisses, includes a "Show debug log"
// button that opens a full-screen overlay with every logged event, plus a
// "Copy log" button so the user can paste the full log back to me.
// v26.24.5: divider card / photo order notices are NOT errors, so they get
// their own orange box (no debug log button). Same spot on the screen.
function jnjShowPhotoNotice(msg) {
  jnjLog("PHOTO-NOTICE", msg);
  let box = document.getElementById("jnjPhotoNotice");
  if (!box) {
    box = document.createElement("div");
    box.id = "jnjPhotoNotice";
    box.style.cssText = "position:fixed;top:12px;left:12px;right:12px;z-index:9998;background:#3a2a0c;border:1px solid #f0a020;color:#fff;padding:14px 44px 14px 16px;border-radius:12px;font-size:14px;line-height:1.4;box-shadow:0 8px 24px rgba(0,0,0,0.4);";
    document.body.appendChild(box);
  }
  box.innerHTML = `
    <div style="font-weight:600;margin-bottom:4px;">Check the divider cards</div>
    <div id="jnjPhotoNoticeMsg" style="font-size:13px;opacity:0.95;word-break:break-word;"></div>
    <button type="button" aria-label="Dismiss" style="position:absolute;top:8px;right:8px;background:transparent;border:none;color:#fff;font-size:22px;line-height:1;cursor:pointer;padding:4px 10px;">×</button>
  `;
  box.querySelector("#jnjPhotoNoticeMsg").textContent = msg;
  box.querySelector("[aria-label='Dismiss']").onclick = () => box.remove();
}

function jnjShowErrorBanner(msg) {
  jnjLog("ERROR-BANNER", msg);
  let banner = document.getElementById("jnjErrorBanner");
  if (!banner) {
    banner = document.createElement("div");
    banner.id = "jnjErrorBanner";
    banner.style.cssText = "position:fixed;top:12px;left:12px;right:12px;z-index:9999;background:#3b1414;border:1px solid #ff5252;color:#fff;padding:14px 44px 14px 16px;border-radius:12px;font-size:14px;line-height:1.4;box-shadow:0 8px 24px rgba(0,0,0,0.4);";
    document.body.appendChild(banner);
  }
  banner.innerHTML = `
    <div style="font-weight:600;margin-bottom:4px;">BNB Sale Builder - error</div>
    <div id="jnjErrorBannerMsg" style="font-size:13px;opacity:0.95;word-break:break-word;margin-bottom:10px;"></div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;">
      <button type="button" id="jnjShowLogBtn" style="background:#ff5252;border:none;color:#fff;font-size:13px;font-weight:600;padding:8px 14px;border-radius:6px;cursor:pointer;">Show debug log</button>
      <button type="button" id="jnjCopyMsgBtn" style="background:transparent;border:1px solid #ff5252;color:#ff8a8a;font-size:13px;padding:8px 14px;border-radius:6px;cursor:pointer;">Copy error message</button>
    </div>
    <button type="button" aria-label="Dismiss" style="position:absolute;top:8px;right:8px;background:transparent;border:none;color:#fff;font-size:22px;line-height:1;cursor:pointer;padding:4px 10px;">×</button>
  `;
  banner.querySelector("#jnjErrorBannerMsg").textContent = msg;
  banner.querySelector("[aria-label='Dismiss']").onclick = () => banner.remove();
  banner.querySelector("#jnjShowLogBtn").onclick = () => jnjShowDebugOverlay();
  banner.querySelector("#jnjCopyMsgBtn").onclick = () => {
    copyText(msg);
  };
}

// v24: Full-screen debug log overlay. Shows the last 500 events as monospace
// text with a big "Copy all" button so the user can paste it back to me.
function jnjShowDebugOverlay() {
  let overlay = document.getElementById("jnjDebugOverlay");
  if (overlay) overlay.remove();
  overlay = document.createElement("div");
  overlay.id = "jnjDebugOverlay";
  overlay.style.cssText = "position:fixed;inset:0;z-index:10000;background:rgba(0,0,0,0.92);color:#eee;padding:20px;display:flex;flex-direction:column;gap:12px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;";
  const log = (window.__jnjDebugLog || []).join("\n") || "(no events logged yet)";
  const summary = `BUILD_ID: ${BUILD_ID}\nURL: ${window.location.href}\nUserAgent: ${navigator.userAgent}\nEvents: ${(window.__jnjDebugLog || []).length}\n`;
  overlay.innerHTML = `
    <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
      <div style="font-size:15px;font-weight:600;color:#7fff9f;flex:1;">Debug log — ${(window.__jnjDebugLog || []).length} events</div>
      <button type="button" id="jnjDbgCopy" style="background:#7fff9f;color:#000;border:none;padding:10px 16px;border-radius:6px;font-size:14px;font-weight:600;cursor:pointer;">Copy all</button>
      <button type="button" id="jnjDbgClose" style="background:transparent;color:#eee;border:1px solid #666;padding:10px 16px;border-radius:6px;font-size:14px;cursor:pointer;">Close</button>
    </div>
    <textarea id="jnjDbgText" readonly style="flex:1;background:#0a0a0a;color:#c8ffce;border:1px solid #333;border-radius:6px;padding:12px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;line-height:1.4;white-space:pre;overflow:auto;resize:none;"></textarea>
  `;
  document.body.appendChild(overlay);
  const ta = overlay.querySelector("#jnjDbgText");
  ta.value = summary + "\n" + log;
  overlay.querySelector("#jnjDbgClose").onclick = () => overlay.remove();
  overlay.querySelector("#jnjDbgCopy").onclick = () => {
    ta.select();
    try {
      navigator.clipboard.writeText(ta.value).then(
        () => toast("Debug log copied — paste it to Ashley"),
        () => { document.execCommand("copy"); toast("Debug log copied"); }
      );
    } catch {
      document.execCommand("copy");
      toast("Debug log copied");
    }
  };
}

function jnjRenderPreview() {
  if (!jnjState) return;
  jnjPreview.classList.remove("hidden");

  // Summary sub-text
  // v25.52: prepend the current sale name so Ashley can see the week
  // in the preview without scrolling back to the form field above.
  const total = jnjState.photos.size;
  const matched = total - jnjState.unmatched.length;
  const currentSale = (jnjSaleName && jnjSaleName.value ? jnjSaleName.value.trim() : "") || "(sale name not set)";
  jnjPreviewSub.textContent = `Sale: ${currentSale} · ${jnjState.items.length} items · ${total} photos · ${matched} matched, ${jnjState.unmatched.length} unmatched. Drag photos between items to fix, or click Retry.`;

  // Restore preference values into fields (only if empty, so we don't clobber user edits)
  jnjRestorePrefs();

  // v25.58: sanity-check lot numbers and seller IDs across each sheet.
  // Real intake sheets are sequential (e.g. 3060, 3061, 3062, 3063...) and
  // every row on ONE sheet has the SAME seller number. When the AI misreads
  // a '6' as a '2' the run breaks (3060, 3021, 3022, 3023) — we flag those
  // rows so Ashley can catch and edit them BEFORE downloading the ZIP.
  //
  // Two flags per item:
  //   suspicious_lot    - item_num breaks the numeric sequence on this sheet
  //   suspicious_seller - sheet_seller_num differs from the sheet's majority
  const _flags = new Map(); // item_num -> {lot: bool, seller: bool}
  try {
    const bySheet = new Map();
    jnjState.items.forEach((it, idx) => {
      const k = (it.sheet_index !== undefined) ? it.sheet_index : 0;
      if (!bySheet.has(k)) bySheet.set(k, []);
      bySheet.get(k).push({ it, idx });
    });
    bySheet.forEach(rows => {
      // Seller sanity: pick the majority seller number for this sheet.
      const sellerCounts = new Map();
      rows.forEach(r => {
        const s = (r.it.sheet_seller_num || "").trim();
        if (s) sellerCounts.set(s, (sellerCounts.get(s) || 0) + 1);
      });
      let majoritySeller = "";
      let bestCount = 0;
      sellerCounts.forEach((c, s) => { if (c > bestCount) { bestCount = c; majoritySeller = s; } });

      // Lot sanity: look at numeric item_nums on this sheet.
      // v25.59: use a MAJORITY-CLUSTER approach so misreads that stay
      // internally sequential (e.g. 3062, 3063 read as 3022, 3023) still
      // get caught. We find the biggest cluster of numbers that are
      // close together (within ±10 of each other) and flag anything
      // outside that cluster.
      const nums = rows.map(r => {
        const n = parseInt((r.it.item_num || "").replace(/[^0-9]/g, ""), 10);
        return Number.isFinite(n) ? n : null;
      });
      const validNums = nums.filter(n => n !== null);
      // Find the majority cluster: for each number, count how many other
      // numbers on the sheet are within ±20 of it. The number with the
      // most neighbors is the "anchor" of the majority cluster.
      let anchor = null;
      let anchorScore = 0;
      const CLUSTER_RADIUS = 20;
      validNums.forEach(n => {
        const score = validNums.filter(m => Math.abs(m - n) <= CLUSTER_RADIUS).length;
        if (score > anchorScore) { anchorScore = score; anchor = n; }
      });
      // Anchor must represent a real majority (≥50% of rows) before we
      // trust it enough to flag outliers.
      const isMajorityAnchor = anchor !== null && anchorScore >= Math.ceil(validNums.length / 2) && validNums.length >= 3;

      rows.forEach((r, i) => {
        const key = r.it.item_num;
        if (!_flags.has(key)) _flags.set(key, { lot: false, seller: false });
        const f = _flags.get(key);

        // Seller mismatch flag
        if (majoritySeller && r.it.sheet_seller_num && r.it.sheet_seller_num.trim() !== majoritySeller) {
          f.seller = true;
        }

        // Lot cluster flag: is this number outside the majority cluster?
        const cur = nums[i];
        if (cur !== null && isMajorityAnchor && Math.abs(cur - anchor) > CLUSTER_RADIUS) {
          f.lot = true;
        }
      });
    });
  } catch (err) {
    jnjLog("SANITY-CHECK-ERR", err);
  }

  // Show a warning banner at the top if anything is flagged.
  let flaggedCount = 0;
  _flags.forEach(f => { if (f.lot || f.seller) flaggedCount++; });
  if (flaggedCount > 0) {
    jnjPreviewSub.textContent += `  ⚠️ ${flaggedCount} row${flaggedCount === 1 ? "" : "s"} may have an OCR misread — look for the yellow highlight.`;
  }

  // Items list
  jnjItemsList.innerHTML = "";
  let _lastRenderedSheet = null;
  for (let _rIdx = 0; _rIdx < jnjState.items.length; _rIdx++) {
    const it = jnjState.items[_rIdx];
    // v25.59: insert a lightweight sheet header the first time we see a new
    // sheet_index. It shows the boxed seller # and the range of lot numbers,
    // plus a "Renumber from…" button so Ashley can systematically fix a
    // whole sheet when the AI misread a digit consistently (e.g. read every
    // 6 as a 2 — 3062,3063,3064,3065,3066 became 3022,3023,3024,3025,3026).
    const currentSheetKey = it.sheet_index !== undefined ? it.sheet_index : 0;
    if (currentSheetKey !== _lastRenderedSheet) {
      _lastRenderedSheet = currentSheetKey;
      // Collect this sheet's item numbers.
      const sheetItems = jnjState.items.filter(x => (x.sheet_index !== undefined ? x.sheet_index : 0) === currentSheetKey);
      const sheetNums = sheetItems.map(x => parseInt((x.item_num || "").replace(/[^0-9]/g,""), 10)).filter(n => Number.isFinite(n));
      const minN = sheetNums.length ? Math.min(...sheetNums) : "?";
      const maxN = sheetNums.length ? Math.max(...sheetNums) : "?";
      const sellerSample = (sheetItems[0] && sheetItems[0].sheet_seller_num) || "?";
      const header = document.createElement("div");
      header.className = "jnj-sheet-header";
      header.innerHTML = `
        <div class="jnj-sheet-header-title">
          📄 Sheet ${currentSheetKey + 1}
          <span class="jnj-sheet-header-meta">Seller ${escapeHtml(sellerSample)} · Lots ${minN}–${maxN} · ${sheetItems.length} rows</span>
        </div>
        <button class="jnj-renumber-btn" data-sheet="${currentSheetKey}" data-first="${minN}" title="Fix systematic misreads by resetting all lot numbers on this sheet in sequence">✏️ Fix lot #s on this sheet</button>
      `;
      jnjItemsList.appendChild(header);
    }

    const card = document.createElement("div");
    card.className = "jnj-item-card";
    card.dataset.itemNum = it.item_num;
    // v25.73: unique row key for photo bucket lookup (handles duplicate item_nums).
    card.dataset.rowKey = it._row_key || "";
    // v25.58: attach flag classes so CSS can highlight suspicious rows.
    const flg = _flags.get(it.item_num) || { lot: false, seller: false };
    if (flg.lot) card.classList.add("jnj-flag-lot");
    if (flg.seller) card.classList.add("jnj-flag-seller");

    // v25.8: lot codes and item numbers are INLINE-EDITABLE. Tap the pill
    // to correct any OCR misread (e.g. "116C" → "4B"). Fixes ride along
    // through to the CSV / ZIP export automatically because we mutate
    // jnjState.items[i] on blur.
    // v25.9: seller # from the sheet's boxed number is shown as its own
    // editable pill on each row — so Ashley can see the grouping visually
    // and tap-fix any item that got attached to the wrong seller box.
    const lotHtml = `<span class="lot-code lot-code-editable" contenteditable="true" spellcheck="false" data-field="lot_code" title="Tap to fix lot code">${escapeHtml(it.lot_code || "—")}</span>`;
    const sellerHtml = `<span class="seller-pill seller-pill-editable" contenteditable="true" spellcheck="false" data-field="sheet_seller_num" title="Seller # from the boxed number on the sheet — tap to fix">SELLER ${escapeHtml(it.sheet_seller_num || "?")}</span>`;
    // v25.73: lookup by _row_key (unique) instead of item_num (may repeat).
    const photos = jnjState.itemPhotos[it._row_key] || [];
    const photosHtml = photos.length
      ? photos.map(fname => jnjPhotoThumbHtml(fname)).join("")
      : `<div class="jnj-item-photos empty">no photo</div>`;

    // Determine badge from first photo (if any)
    let badgeHtml = "";
    if (photos.length) {
      const firstInfo = jnjState.photos.get(photos[0]);
      const kind = firstInfo ? firstInfo.match_kind : "none";
      const label = { tag: "TAG", desc: "DESC", order: "ORDER", manual: "MANUAL", none: "" }[kind] || "";
      if (label) badgeHtml = `<span class="jnj-match-badge ${kind}">${label}</span>`;
    }

    // v25.52: preview now explicitly labels the three IDs Ashley needs
    // to see per item: Lot # (item_num), Location (lot_code from right
    // column of the sheet), and the boxed Seller # from the top of the
    // sheet. Sale week is one level up in the sale-name form field.
    card.innerHTML = `
      <div class="jnj-item-num"><span contenteditable="true" spellcheck="false" data-field="item_num" title="Tap to fix Lot #" style="cursor:text;">${escapeHtml(it.item_num)}</span><small>Lot · #${jnjState.items.indexOf(it) + 1}</small></div>
      <div class="jnj-item-desc">
        <div class="jnj-item-meta">
          ${sellerHtml}
          <span class="jnj-meta-label">Location:</span> ${lotHtml}
        </div>
        <div class="jnj-item-desc-text"><span contenteditable="true" spellcheck="false" data-field="description" title="Tap to fix description" style="cursor:text;">${escapeHtml(it.description)}</span></div>
      </div>
      <div class="jnj-item-actions">
        ${badgeHtml}
        <div class="jnj-item-photos">${photosHtml}</div>
        <div class="jnj-nudge-row" style="display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end;">
          <button type="button" class="jnj-retry-btn" data-nudge="first-up" title="Move this lot's FIRST photo to the end of the lot above">↑ First photo up</button>
          <button type="button" class="jnj-retry-btn" data-nudge="last-down" title="Move this lot's LAST photo to the start of the lot below">↓ Last photo down</button>
          <button type="button" class="jnj-retry-btn" data-nudge="all-up" title="This lot's photos join the lot above, and every lot below moves up one">⇈ Shift all up from here</button>
          <button type="button" class="jnj-retry-btn" data-nudge="all-down" title="This lot's photos move to the lot below, and every lot below moves down one">⇊ Shift all down from here</button>
          <button class="jnj-retry-btn" data-item="${escapeAttr(it.item_num)}">↻ Retry match</button>
        </div>
      </div>
    `;
    jnjItemsList.appendChild(card);
    bnbPaintAiFlags(it, card);

    // Wire up inline editors — on blur, write back to jnjState.items so
    // downstream CSV/ZIP export uses the corrected values.
    const currentItem = it;
    card.querySelectorAll("[contenteditable='true']").forEach(el => {
      el.addEventListener("blur", () => {
        const field = el.dataset.field;
        let val = (el.textContent || "").trim();
        if (field === "lot_code" && (val === "\u2014" || val === "-")) val = "";
        // Strip the "SELLER " prefix if the user left it in.
        if (field === "sheet_seller_num") val = val.replace(/^SELLER\s*/i, "").trim();
        if (field === "sheet_seller_num" && (val === "?" || val === "—" || val === "-")) val = "";
        // Uppercase item_num / lot_code to match sanitizer downstream
        if (field === "item_num" || field === "lot_code" || field === "sheet_seller_num") val = val.toUpperCase().replace(/\s+/g, "");
        if (currentItem[field] !== val) {
          jnjLog("USER-EDIT", `item#${jnjState.items.indexOf(currentItem)+1} ${field}: "${currentItem[field]}" → "${val}"`);
          currentItem[field] = val;
          // Re-render text but don't nuke the DOM (keeps focus friendly)
          if (field === "lot_code") el.textContent = val || "\u2014";
          if (field === "sheet_seller_num") el.textContent = `SELLER ${val || "?"}`;
        }
      });
      // Enter commits (blurs)
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); el.blur(); }
      });
    });

    // Drag targets
    card.addEventListener("dragover", (e) => {
      if (e.dataTransfer.types.includes("application/x-jnj-photo")) {
        e.preventDefault();
        card.classList.add("drag-over");
      }
    });
    card.addEventListener("dragleave", () => card.classList.remove("drag-over"));
    // v26: item-card drop accepts BOTH cases:
    //   1. Another lot's thumb (existing behavior) — reassigns photo to this lot
    //   2. OS file(s) from Finder/Explorer (NEW) — adds photo directly to THIS lot
    // Case 2 is Ashley's explicit request: dragging in a mid-review missing
    // photo without going through the AI matcher (which uses QR codes and
    // would disrupt the whole shift). We route the file into the lot's
    // itemPhotos array under a synthetic filename prefixed with 'manual-'
    // so downstream ZIP export sees it like any other photo.
    card.addEventListener("dragover", (e) => {
      // If the drag carries files, allow the drop — keep drag-over class on.
      if (e.dataTransfer.types.includes("Files")) {
        e.preventDefault();
        card.classList.add("drag-over");
      }
    });
    card.addEventListener("drop", (e) => {
      // Case 1: existing lot-to-lot photo move.
      // v26.10: If the drag carries a JSON list of filenames (multi-select),
      // move all of them. Otherwise fall back to the single-photo string.
      if (e.dataTransfer.types.includes("application/x-jnj-photo")) {
        e.preventDefault();
        card.classList.remove("drag-over");
        let fnames = [];
        const listPayload = e.dataTransfer.getData("application/x-jnj-photo-list");
        if (listPayload) {
          try { fnames = JSON.parse(listPayload); } catch { fnames = []; }
        }
        if (!fnames.length) {
          const single = e.dataTransfer.getData("application/x-jnj-photo");
          if (single) fnames = [single];
        }
        fnames.forEach(f => jnjMovePhotoTo(f, it._row_key, /*skipRender=*/true));
        if (fnames.length > 1) toast(`Moved ${fnames.length} photos to ${it.item_num}.`);
        jnjSelectedPhotos.clear();
        jnjSelectedPhoto = null;
        jnjLastClickedPhoto = null;
        jnjRenderPreview();
        return;
      }
      // Case 2 (v26): OS file drop from Finder — add to THIS lot only.
      const files = Array.from(e.dataTransfer.files || []);
      if (files.length) {
        e.preventDefault();
        card.classList.remove("drag-over");
        jnjAddPhotosToLot(it._row_key, files);
      }
    });
    // Retry button
    card.querySelector(".jnj-retry-btn[data-item]").addEventListener("click", () => jnjRetryMatch(it._row_key));
    // v26.27.0: move photos only to the lot right above or below, in order.
    card.querySelectorAll("[data-nudge]").forEach(b => b.addEventListener("click", () => jnjNudgePhotos(it._row_key, b.dataset.nudge)));
  }

  // Unmatched photos pool
  jnjUnmatched.innerHTML = jnjState.unmatched.length
    ? jnjState.unmatched.map(fname => jnjPhotoThumbHtml(fname, true)).join("")
    : "<em>none</em>";
  jnjUnmatched.addEventListener("dragover", (e) => {
    if (e.dataTransfer.types.includes("application/x-jnj-photo")) {
      e.preventDefault();
      jnjUnmatched.classList.add("drag-over");
    }
  });
  jnjUnmatched.addEventListener("dragleave", () => jnjUnmatched.classList.remove("drag-over"));
  jnjUnmatched.addEventListener("drop", (e) => {
    // v26.10: multi-select aware — unpack the list if present.
    if (!e.dataTransfer.types.includes("application/x-jnj-photo")) return;
    e.preventDefault();
    jnjUnmatched.classList.remove("drag-over");
    let fnames = [];
    const listPayload = e.dataTransfer.getData("application/x-jnj-photo-list");
    if (listPayload) {
      try { fnames = JSON.parse(listPayload); } catch { fnames = []; }
    }
    if (!fnames.length) {
      const single = e.dataTransfer.getData("application/x-jnj-photo");
      if (single) fnames = [single];
    }
    fnames.forEach(f => jnjMovePhotoTo(f, null, /*skipRender=*/true));
    if (fnames.length > 1) toast(`Moved ${fnames.length} photos back to unmatched.`);
    jnjSelectedPhotos.clear();
    jnjSelectedPhoto = null;
    jnjLastClickedPhoto = null;
    jnjRenderPreview();
  });

  // v25.59: wire up per-sheet "Renumber from…" buttons. Ashley enters the
  // correct FIRST lot number for the sheet, and every row on that sheet
  // gets renumbered sequentially (first, first+1, first+2, …). This fixes
  // systematic OCR misreads in one action.
  document.querySelectorAll(".jnj-renumber-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const sheetKey = parseInt(btn.dataset.sheet, 10);
      const suggested = btn.dataset.first || "";
      const input = prompt(`Renumber Sheet ${sheetKey + 1}\n\nWhat is the FIRST lot number on this sheet? (I'll number the rest in sequence.)`, suggested);
      if (!input) return;
      const digitsOnly = input.replace(/[^0-9]/g, "");
      const firstNum = parseInt(digitsOnly, 10);
      if (!Number.isFinite(firstNum)) {
        alert("Please enter a number.");
        return;
      }
      // Preserve any letter prefix the user typed (like G6182 vs 6182).
      const prefixMatch = input.match(/^([A-Za-z]+)/);
      const prefix = prefixMatch ? prefixMatch[1].toUpperCase() : "";
      // Also grab suffix letters after all digits (rare, like 10686FV)
      const suffixMatch = input.match(/^[A-Za-z]*\d+([A-Za-z]+)$/);
      const suffix = suffixMatch ? suffixMatch[1].toUpperCase() : "";

      // v25.73: itemPhotos is now keyed by the stable _row_key (unique per
      // row), so renumbering item_num does NOT invalidate the photo mapping.
      // We just: (a) mutate item_num on affected rows in place, (b) update
      // each affected photo's cached item_num_match string. row_key_match
      // stays valid because _row_key never changes.
      const affected = jnjState.items.filter(x => (x.sheet_index !== undefined ? x.sheet_index : 0) === sheetKey);

      // Rename table so we can log what happened.
      const rename = new Map();
      affected.forEach((it, i) => {
        const newNum = `${prefix}${firstNum + i}${suffix}`;
        if (it.item_num !== newNum) rename.set(it.item_num, newNum);
      });

      // Now mutate item_num for the affected rows.
      affected.forEach((it, i) => {
        it.item_num = `${prefix}${firstNum + i}${suffix}`;
      });

      // Update every photo's cached item_num_match string. Since itemPhotos
      // is keyed by _row_key, we walk it and refresh item_num_match from
      // the current items[] state.
      if (jnjState.photos) {
        const itemByRowKey = new Map(jnjState.items.map(it => [it._row_key, it]));
        Object.entries(jnjState.itemPhotos).forEach(([rowKey, fnames]) => {
          const it = itemByRowKey.get(rowKey);
          const newItemNum = it ? it.item_num : "";
          fnames.forEach(fname => {
            const info = jnjState.photos.get(fname);
            if (info) info.item_num_match = newItemNum;
          });
        });
      }
      jnjLog("RENUMBER", `sheet=${sheetKey + 1} first=${prefix}${firstNum}${suffix} affected=${affected.length} rename=${JSON.stringify([...rename])}`);
      jnjRenderPreview();
      toast(`Renumbered ${affected.length} rows on Sheet ${sheetKey + 1}.`);
    });
  });

  // Wire up all thumbs (drag handlers)
  // v26.10: Multi-select support. If the user has multiple photos
  // selected (Cmd/Ctrl+click or Shift+click added them), dragging ANY
  // one of them drags the whole selection. The dataTransfer payload
  // carries a JSON list of filenames when there are multiple selected,
  // and stays as a single filename when there's only one. Drop targets
  // check for the JSON list first, falling back to the single-photo
  // string for backward compatibility.
  document.querySelectorAll(".jnj-photo-thumb").forEach(el => {
    el.setAttribute("draggable", "true");
    el.addEventListener("dragstart", (e) => {
      const fname = el.dataset.filename;
      // If the dragged photo is part of a multi-selection, drag the whole set.
      // Otherwise, treat it as a fresh single-photo drag.
      let payload = [fname];
      if (jnjSelectedPhotos && jnjSelectedPhotos.size > 1 && jnjSelectedPhotos.has(fname)) {
        payload = Array.from(jnjSelectedPhotos);
      }
      e.dataTransfer.setData("application/x-jnj-photo", payload[0]);
      e.dataTransfer.setData("application/x-jnj-photo-list", JSON.stringify(payload));
      e.dataTransfer.effectAllowed = "move";
      el.classList.add("dragging");
      // Mark all photos in the selection as visually dragging.
      if (payload.length > 1) {
        document.querySelectorAll(".jnj-photo-thumb").forEach(t => {
          if (payload.includes(t.dataset.filename)) t.classList.add("dragging");
        });
      }
    });
    el.addEventListener("dragend", () => {
      document.querySelectorAll(".jnj-photo-thumb.dragging").forEach(t => t.classList.remove("dragging"));
    });
    // Remove-photo button (X)
    const rm = el.querySelector(".jnj-photo-remove");
    if (rm) rm.addEventListener("click", (e) => {
      e.stopPropagation();
      jnjMovePhotoTo(el.dataset.filename, null);
    });
    // v26: Make-main button (★)
    const mm = el.querySelector(".jnj-photo-makemain");
    if (mm) mm.addEventListener("click", (e) => {
      e.stopPropagation();
      jnjMakePhotoMain(el.dataset.filename);
    });
  });
}

function jnjPhotoThumbHtml(fname, isUnmatched = false) {
  const info = jnjState.photos.get(fname);
  if (!info) return "";
  // v26.10.4: check the multi-select SET, not just the legacy single var.
  // This is why the blue outline wasn't appearing when tapping photos.
  const selected = (jnjSelectedPhotos && jnjSelectedPhotos.has(fname)) || jnjSelectedPhoto === fname ? " selected" : "";
  const cls = (isUnmatched ? "jnj-photo-thumb unmatched" : "jnj-photo-thumb") + selected;
  const tagBadge = info.tag_read ? ` title="Tag: ${escapeAttr(info.tag_read)}"` : (info.description_read ? ` title="${escapeAttr(info.description_read)}"` : "");
  // v26: figure out if THIS is the first (main) photo in its lot so we can
  // show a MAIN badge and hide the “make main” button for it.
  let isMain = false;
  if (!isUnmatched && info.row_key_match) {
    const bucket = jnjState.itemPhotos[info.row_key_match];
    if (bucket && bucket[0] === fname) isMain = true;
  }
  const mainBadge = isMain ? `<span class="jnj-photo-main-badge" title="This photo is the cover / main photo for this lot">MAIN</span>` : "";
  const makeMainBtn = (!isUnmatched && !isMain && info.row_key_match)
    ? `<button class="jnj-photo-makemain" title="Make this the main / cover photo for this lot">★</button>`
    : "";
  return `<div class="${cls}${isMain ? ' is-main' : ''}" data-filename="${escapeAttr(fname)}"${tagBadge}>
    <img src="${info.thumb}" alt="" />
    ${mainBadge}
    ${makeMainBtn}
    <button class="jnj-photo-remove" title="Remove">×</button>
  </div>`;
}

// v26: promote a photo to position 0 of its lot (→ becomes the main / cover).
function jnjMakePhotoMain(fname) {
  if (!jnjState) return;
  const info = jnjState.photos.get(fname);
  if (!info || !info.row_key_match) return;
  const bucket = jnjState.itemPhotos[info.row_key_match];
  if (!bucket) return;
  const idx = bucket.indexOf(fname);
  if (idx <= 0) return;   // already main or not in bucket
  bucket.splice(idx, 1);
  bucket.unshift(fname);
  const item = jnjState.items.find(i => i._row_key === info.row_key_match);
  toast(`Set as main photo for ${item ? item.item_num : "lot"}.`);
  jnjRenderPreview();
}

// Mobile tap-to-assign + v26.10 multi-select.
//   - Plain click on a photo: select it (single). Click same photo again to deselect.
//   - Cmd/Ctrl+click: toggle that photo's membership in the selection set.
//   - Shift+click: extend the selection from the last-clicked photo to this one
//     (in DOM order — how they appear on screen).
//   - Click an item card with a selection: move ALL selected photos there.
//   - Click the Unmatched area with a selection: unassign ALL selected.
//   - Click empty space: clear the selection.
let jnjSelectedPhoto = null;       // legacy single (kept for backward-compat)
let jnjSelectedPhotos = new Set(); // v26.10 multi-select set
let jnjLastClickedPhoto = null;    // anchor for shift+click range
document.addEventListener("click", (e) => {
  if (!jnjState) return;
  // Ignore remove-button clicks — they have their own handler
  if (e.target.closest(".jnj-photo-remove")) return;
  if (e.target.closest(".jnj-photo-makemain")) return;   // v26
  // Ignore any actual button/link/input clicks
  if (e.target.closest("button, a, input, textarea, select, label")) return;

  const thumb = e.target.closest(".jnj-photo-thumb");
  const itemCard = e.target.closest(".jnj-item-card");
  const isMeta = e.metaKey || e.ctrlKey;
  const isShift = e.shiftKey;

  if (thumb) {
    const fname = thumb.dataset.filename;

    // v26.10.3: NO KEYS NEEDED. Ashley's rule — tap-to-toggle.
    // Each plain click toggles a photo in/out of the selection set.
    // Tap the first photo, tap the second, tap the third — all three
    // stay selected. Drag any one of them to move the whole group.
    // Tap a selected photo again to remove it from the group.
    // Shift+click still works as a range shortcut (Finder-style).
    if (isShift && jnjLastClickedPhoto) {
      const allThumbs = Array.from(document.querySelectorAll(".jnj-photo-thumb"));
      const names = allThumbs.map(t => t.dataset.filename);
      const a = names.indexOf(jnjLastClickedPhoto);
      const b = names.indexOf(fname);
      if (a >= 0 && b >= 0) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        for (let i = lo; i <= hi; i++) jnjSelectedPhotos.add(names[i]);
      } else {
        jnjSelectedPhotos.add(fname);
      }
    } else {
      // Plain click OR Cmd/Ctrl+click — both behave the same:
      // toggle this photo in the selection.
      if (jnjSelectedPhotos.has(fname)) {
        jnjSelectedPhotos.delete(fname);
      } else {
        jnjSelectedPhotos.add(fname);
      }
    }
    jnjLastClickedPhoto = fname;
    jnjSelectedPhoto = jnjSelectedPhotos.size === 1 ? Array.from(jnjSelectedPhotos)[0] : null;
    if (jnjSelectedPhotos.size > 0) {
      toast(`${jnjSelectedPhotos.size} photo${jnjSelectedPhotos.size === 1 ? "" : "s"} selected. Drag any one to move them, or tap an item card to assign.`);
    }
    jnjRenderPreview();
  } else if (itemCard && jnjSelectedPhotos.size > 0) {
    // Click an item card with selected photos -> assign all of them
    const rowKey = itemCard.dataset.rowKey || itemCard.dataset.itemNum;
    const itemNum = itemCard.dataset.itemNum;
    if (rowKey) {
      const toMove = Array.from(jnjSelectedPhotos);
      toMove.forEach(f => jnjMovePhotoTo(f, rowKey, /*skipRender=*/true));
      toast(`Assigned ${toMove.length} photo${toMove.length === 1 ? "" : "s"} to ${itemNum}.`);
      jnjSelectedPhotos.clear();
      jnjSelectedPhoto = null;
      jnjLastClickedPhoto = null;
      jnjRenderPreview();
    }
  } else if (jnjSelectedPhotos.size > 0 && e.target.closest("#jnjUnmatched")) {
    // Click Unmatched with a selection -> unassign all selected
    const toMove = Array.from(jnjSelectedPhotos);
    toMove.forEach(f => jnjMovePhotoTo(f, null, /*skipRender=*/true));
    toast(`Moved ${toMove.length} photo${toMove.length === 1 ? "" : "s"} back to unmatched.`);
    jnjSelectedPhotos.clear();
    jnjSelectedPhoto = null;
    jnjLastClickedPhoto = null;
    jnjRenderPreview();
  }
  // v26.10.3: NO auto-clear on empty-area clicks. Ashley's flow taps
  // photos then reads the sheet then taps more photos — clicking blank
  // space between them shouldn't nuke the selection. To clear, tap the
  // selected photos again OR complete an assignment (which auto-clears).
});

// v25.73: `target` is now a _row_key (unique) rather than item_num.
// Callers pass it.item_num pre-25.73 or it._row_key from 25.73 on;
// we resolve either one to the correct bucket for backward compatibility.
// v26.10: added optional `skipRender` — when moving many photos in a
// loop (multi-select drop or bulk assign), pass true to defer the
// expensive jnjRenderPreview() call until after the last move.
/* v26.27.0: NUDGE PHOTOS. Photos only ever move to the lot right above or
   right below, and always stay in the order they were taken. SAME PICS lots
   are skipped over. No AI, no confirm step. */
function jnjNudgePhotos(rowKey, how) {
  if (!jnjState) return;
  const st = jnjState;
  const chain = st.items.filter(it => !/SAME\s*PICS?/i.test(it.description || ""));
  const pos = chain.findIndex(it => it._row_key === rowKey);
  if (pos < 0) return;
  const get = (it) => (st.itemPhotos[it._row_key] = st.itemPhotos[it._row_key] || []);
  const stamp = (it) => {
    for (const f of get(it)) {
      const info = st.photos.get(f);
      if (info) { info.item_num_match = it.item_num; info.row_key_match = it._row_key; }
    }
  };
  const cur = chain[pos], prev = chain[pos - 1], next = chain[pos + 1];
  if (how === "first-up") {
    if (!prev) { toast("This is the first lot, there is no lot above."); return; }
    if (!get(cur).length) { toast("This lot has no photos."); return; }
    get(prev).push(get(cur).shift());
    stamp(prev);
  } else if (how === "last-down") {
    if (!next) { toast("This is the last lot, there is no lot below."); return; }
    if (!get(cur).length) { toast("This lot has no photos."); return; }
    get(next).unshift(get(cur).pop());
    stamp(next);
  } else if (how === "all-up") {
    if (!prev) { toast("This is the first lot, there is no lot above."); return; }
    st.itemPhotos[prev._row_key] = [...get(prev), ...get(cur)];
    for (let k = pos; k < chain.length - 1; k++) st.itemPhotos[chain[k]._row_key] = get(chain[k + 1]).slice();
    st.itemPhotos[chain[chain.length - 1]._row_key] = [];
    for (let k = pos - 1; k < chain.length; k++) stamp(chain[k]);
  } else if (how === "all-down") {
    if (!next) { toast("This is the last lot, there is no lot below."); return; }
    const last = chain.length - 1;
    const tail = [...get(chain[last - 1]), ...get(chain[last])];
    for (let k = last - 1; k > pos; k--) st.itemPhotos[chain[k]._row_key] = get(chain[k - 1]).slice();
    st.itemPhotos[chain[last]._row_key] = tail;
    st.itemPhotos[cur._row_key] = [];
    for (let k = pos; k < chain.length; k++) stamp(chain[k]);
  }
  jnjLog("NUDGE", how, `lot ${cur.item_num}`);
  jnjRenderPreview();
}

function jnjMovePhotoTo(fname, target, skipRender = false) {
  if (!jnjState) return;
  // Remove from wherever it currently is
  for (const key of Object.keys(jnjState.itemPhotos)) {
    jnjState.itemPhotos[key] = jnjState.itemPhotos[key].filter(f => f !== fname);
  }
  jnjState.unmatched = jnjState.unmatched.filter(f => f !== fname);

  // Add to target
  if (target === null) {
    jnjState.unmatched.push(fname);
    const info = jnjState.photos.get(fname);
    if (info) { info.item_num_match = ""; info.row_key_match = ""; info.match_kind = "none"; }
  } else {
    // Resolve target: it may be a row_key (v25.73+) or an item_num (legacy).
    let bucketKey = target;
    let matchedItem = jnjState.items.find(i => i._row_key === target);
    if (!matchedItem) {
      matchedItem = jnjState.items.find(i => i.item_num === target);
      if (matchedItem) bucketKey = matchedItem._row_key;
    }
    if (bucketKey && jnjState.itemPhotos[bucketKey] !== undefined) {
      jnjState.itemPhotos[bucketKey].push(fname);
      const info = jnjState.photos.get(fname);
      if (info) {
        info.item_num_match = matchedItem ? matchedItem.item_num : "";
        info.row_key_match = bucketKey;
        info.match_kind = "manual";
      }
    }
  }
  if (!skipRender) jnjRenderPreview();
}

/* -------------------- v26: Add photos to a specific lot from Finder -----
   Called when the user drops one or more image files from Finder/Explorer
   directly onto an item card. Skips the AI matcher entirely (Ashley's
   explicit requirement — the AI matches by QR codes and running it mid-
   review would disrupt the whole shift). Each dropped file is:
     - Registered under a synthetic filename ("manual-<random>-<origname>")
       to avoid collisions with real batch photos of the same name
     - Turned into a data-URL thumb via FileReader for immediate preview
     - Added to the target lot's itemPhotos bucket (order: appended)
     - Made available to the ZIP builder via jnjState.photos.get(fname).file
   All updates trigger a single jnjRenderPreview() after the last file loads. */
function jnjAddPhotosToLot(rowKey, files) {
  if (!jnjState) return;
  // Filter to real images the browser can render.
  const usable = files.filter(f => {
    const n = (f.name || "").toLowerCase();
    const t = f.type || "";
    return t.startsWith("image/") || /\.(jpe?g|png|heic|heif|webp)$/i.test(n);
  });
  if (!usable.length) {
    toast("Nothing usable in that drop — need image files.");
    return;
  }
  if (!jnjState.itemPhotos[rowKey]) jnjState.itemPhotos[rowKey] = [];
  const item = jnjState.items.find(i => i._row_key === rowKey);
  const lotLabel = item ? (item.item_num || "(lot)") : "(lot)";
  let pending = usable.length;
  let added = 0;
  usable.forEach(file => {
    // Synthetic filename to prevent collision with existing photo keys.
    const stamp = Math.random().toString(36).slice(2, 8);
    const synth = `manual-${stamp}-${file.name || "photo.jpg"}`;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        jnjState.photos.set(synth, {
          id: `manual-${stamp}`,
          file: file,
          thumb: reader.result,       // data:image/jpeg;base64,… for immediate render
          tag_read: "",
          description_read: "[manually added]",
          item_num_match: item ? item.item_num : "",
          row_key_match: rowKey,
          match_kind: "manual",
          dhash: "",
          is_blank: false,
        });
        jnjState.itemPhotos[rowKey].push(synth);
        added += 1;
      } catch (err) {
        console.warn("Failed to add manual photo", file.name, err);
      }
      pending -= 1;
      if (pending === 0) {
        toast(`Added ${added} photo${added === 1 ? "" : "s"} to ${lotLabel}.`);
        jnjRenderPreview();
      }
    };
    reader.onerror = () => {
      console.warn("FileReader failed for", file.name);
      pending -= 1;
      if (pending === 0) {
        toast(`Added ${added} photo${added === 1 ? "" : "s"} to ${lotLabel}.`);
        jnjRenderPreview();
      }
    };
    reader.readAsDataURL(file);
  });
}

// v25.73: takes _row_key (unique per item) as arg. jnjMovePhotoTo still
// handles item_num for backward-compat if an older path passes one in.
async function jnjRetryMatch(rowKey) {
  if (!jnjState) return;
  const bucket = jnjState.itemPhotos[rowKey] || [];
  if (bucket.length === 0) {
    toast("No photo assigned to retry.");
    return;
  }
  const item = jnjState.items.find(i => i._row_key === rowKey);
  const itemNum = item ? item.item_num : "";
  // Pop the first photo, ask AI to re-match it
  const fname = bucket[0];
  const info = jnjState.photos.get(fname);
  if (!info) return;

  // Move it to unmatched first
  jnjState.itemPhotos[rowKey] = jnjState.itemPhotos[rowKey].filter(f => f !== fname);
  jnjState.unmatched.push(fname);
  jnjRenderPreview();

  // Ask backend for a new match (excluding the item that was wrong)
  try {
    const fd = new FormData();
    fd.append("photo_id", info.id || fname);
    fd.append("description", info.description_read || "");
    // Filter out the wrong item from the list we send. Use _row_key so we
    // don't accidentally drop a different item that shares the same lot #.
    const filteredItems = jnjState.items.filter(i => i._row_key !== rowKey);
    fd.append("items_json", JSON.stringify(filteredItems));
    const res = await fetch(JNJ_REMATCH_URL, { method: "POST", body: fd });
    if (!res.ok) throw new Error(`retry failed (${res.status})`);
    const data = await res.json();
    if (data.item_num_match) {
      // Backend returns an item_num; jnjMovePhotoTo will resolve to _row_key.
      jnjMovePhotoTo(fname, data.item_num_match);
      toast(`Re-matched to ${data.item_num_match}.`);
    } else {
      toast("AI couldn't confidently re-match. Drag it manually.");
    }
  } catch (e) {
    toast(e.message || "Retry failed");
  }
}

async function jnjDownloadZip() {
  if (!jnjState) return;
  if (bnbIsOn()) return bnbDownloadZip();   // v26.18.0: BNB export
  const saleName = jnjSaleName.value.trim();
  const sellerId = jnjSellerId.value.trim();
  const sellerStart = parseInt(jnjSellerStart.value.trim() || "1000", 10);
  if (!saleName) { toast("Please enter the Category / Sale name."); jnjSaleName.focus(); return; }
  if (!sellerId) { toast("Please enter the Seller ID prefix."); jnjSellerId.focus(); return; }

  jnjSavePrefs();

  jnjDownloadBtn.disabled = true;
  const originalText = jnjDownloadBtn.textContent;
  jnjDownloadBtn.textContent = "Building zip…";

  try {
    // v25.62: build photo_map by walking jnjState.items IN ORDER — not by
    // Object.entries(itemPhotos), which may be out of order after edits or
    // renumbers. Order matters because the server-side ZIP builder gives
    // photos sequential filenames (SEP 001, 002, 003…) in the same order
    // it iterates items. If the browser sends photos in a different order
    // than items iterate, the photo filenames in the CSV can end up mapped
    // to the wrong lot on J&J's website.
    //
    // v25.73 hotfix: itemPhotos is now keyed by _row_key (unique per item),
    // not by item_num (which can repeat across sheets). Iterate items in
    // order and look up their photos by _row_key. The photo_map still maps
    // filename→item_num because that's what the server-side CSV builder
    // and jnjonlineauction.com actually need on the row.
    const photoMap = {};
    for (const it of jnjState.items) {
      const bucketKey = it._row_key || it.item_num;
      const fnames = (jnjState.itemPhotos && jnjState.itemPhotos[bucketKey]) || [];
      for (const fname of fnames) photoMap[fname] = it.item_num;
    }

    const fd = new FormData();
    fd.append("sale_name", saleName);
    fd.append("seller_id", sellerId);
    fd.append("seller_start", String(sellerStart));
    fd.append("items_json", JSON.stringify(jnjState.items));
    fd.append("photo_map_json", JSON.stringify(photoMap));
    // Attach every matched photo file. v25.18: log EVERY attach so we can see
    // in the debug log whether photos actually made it into the multipart body.
    // Previously we saw a ZIP with 0 photos even though preview showed 83
    // matched — need to know if browser attached them or dropped them silently.
    let attachedCount = 0, missingFile = 0, missingInfo = 0;
    let totalBytes = 0;
    for (const fname of Object.keys(photoMap)) {
      const info = jnjState.photos.get(fname);
      if (!info) { missingInfo++; continue; }
      if (!info.file) { missingFile++; continue; }
      fd.append("photos", info.file, fname);
      attachedCount++;
      totalBytes += info.file.size || 0;
    }
    jnjLog("ZIP-UPLOAD", `photoMap has ${Object.keys(photoMap).length} entries; attached ${attachedCount} photos to FormData (${(totalBytes/1024/1024).toFixed(1)} MB total); missingInfo=${missingInfo}, missingFile=${missingFile}`);
    if (attachedCount === 0 && Object.keys(photoMap).length > 0) {
      toast(`WARNING: 0 of ${Object.keys(photoMap).length} matched photos attached to upload — tap the version badge to see the debug log.`);
    }

    const res = await fetch(JNJ_ZIP_URL, { method: "POST", body: fd });
    if (!res.ok) {
      let msg = `server error (${res.status})`;
      try { const j = await res.json(); msg = j.detail || msg; } catch {}
      throw new Error(msg);
    }
    const blob = await res.blob();
    const cd = res.headers.get("Content-Disposition") || "";
    const match = cd.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : `jnj-sale-${jnjState.items.length}items.zip`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
    toast("Zip downloaded.");
  } catch (e) {
    console.error(e);
    toast(e.message || "Download failed");
  } finally {
    jnjDownloadBtn.disabled = false;
    jnjDownloadBtn.textContent = originalText;
  }
}

jnjDownloadBtn.addEventListener("click", jnjDownloadZip);
{ const b = document.getElementById("bnbAiCheckBtn"); if (b) b.addEventListener("click", () => bnbRunAiCheck()); }
jnjCancelBtn.addEventListener("click", () => {
  if (confirm("Discard this sale preview?")) jnjResetState();
});

// v22: bottom-of-preview download + cancel buttons so Dave doesn't have to
// scroll back to the top to find the Download ZIP button after reviewing
// dozens of items across multiple sheets. Both bottom buttons just delegate
// to the top ones — that keeps the disable/enable + "Building zip…" state
// logic in exactly one place.
const jnjDownloadBtnBottom = document.getElementById("jnjDownloadBtnBottom");
const jnjCancelBtnBottom = document.getElementById("jnjCancelBtnBottom");
if (jnjDownloadBtnBottom) {
  jnjDownloadBtnBottom.addEventListener("click", () => jnjDownloadBtn.click());
}
if (jnjCancelBtnBottom) {
  jnjCancelBtnBottom.addEventListener("click", () => jnjCancelBtn.click());
}
// Keep the bottom download button's label + disabled state visually in sync
// with the top one while the zip is being built. We watch the top button and
// mirror its state to the bottom.
if (jnjDownloadBtnBottom && "MutationObserver" in window) {
  const syncBottom = () => {
    jnjDownloadBtnBottom.disabled = jnjDownloadBtn.disabled;
    // Only mirror text when the top button is in the "Building zip…" state or
    // returning to its default — don't override the bottom's own label otherwise.
    if (jnjDownloadBtn.disabled) {
      jnjDownloadBtnBottom.textContent = jnjDownloadBtn.textContent;
    } else {
      jnjDownloadBtnBottom.textContent = "Download ZIP";
    }
  };
  new MutationObserver(syncBottom).observe(jnjDownloadBtn, {
    attributes: true, childList: true, characterData: true, subtree: true,
  });
}

/* -------------------- Init -------------------- */
tryAuth();
if (!lockScreen.classList.contains("hidden")) {
  passwordInput.focus();
}
