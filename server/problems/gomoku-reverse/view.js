/**
 * This pack's renderer, served at `GET /api/problems/gomoku-reverse/view.js`.
 *
 * The frontend imports this file and calls:
 *
 *   const el = render(game.data, { replay: true });
 *   container.append(el);
 *
 * `game.data` is whatever the judge bundled under `outcome.data` -- the
 * platform copies it verbatim and never interprets it (L57). For this pack
 * that is:
 *
 *   board    string[][]   "b" | "w" | "" per cell, row-major (11x11 here)
 *   moves    [r, c][]     in play order
 *   black    "a" | "b"    which side moved first
 *   timing   {a: {moves}, b: {moves}}
 *   foul     string       present only when a shape decided the game
 *
 * **Nothing here reads the platform's identity fields** (`recordId`,
 * `playerA`, `result`, …). They are not part of `data`, and a renderer that
 * needed them would be coupling this pack's rendering to the platform's
 * envelope. `data` is self-contained on purpose: the board, whose move it
 * was, and how the game ended are all properties of the game.
 *
 * The one thing `data` cannot say is *who* won, because the judge deals in
 * sides (`a` / `b`), not usernames. `render` accepts an optional `players`
 * option for that: `{ a: "alice", b: "bob" }`. Without it the board draws
 * and the result line says which side won.
 */

const STYLE = `
.gomoku-wrap { display: flex; flex-direction: column; gap: .75rem; }
.gomoku-meta {
  display: flex; flex-wrap: wrap; gap: 1rem; align-items: baseline;
  font-size: .9rem;
}
.gomoku-meta strong { font-weight: 600; }
.gomoku-board {
  display: grid; gap: 0;
  width: min(100%, 34rem); aspect-ratio: 1;
  background: var(--pico-secondary-background, #d9b382);
  border: 1px solid var(--pico-muted-border-color, #a9845a);
  /* The grid's own line drawing: a cell border on every cell except the
   * last row/column makes the outer edge single-width. */
}
.gomoku-cell {
  position: relative;
  border-right: 1px solid var(--pico-muted-border-color, #a9845a);
  border-bottom: 1px solid var(--pico-muted-border-color, #a9845a);
}
.gomoku-cell.last-col { border-right: 0; }
.gomoku-cell.last-row { border-bottom: 0; }
.gomoku-stone {
  position: absolute; inset: 18%; border-radius: 50%;
  box-shadow: inset 0 -1px 2px rgba(0,0,0,.25);
}
.gomoku-stone.black { background: #1b1b1b; }
.gomoku-stone.white { background: #f7f7f7; border: 1px solid #9a9a9a; }
.gomoku-stone.latest { outline: 2px solid #d33; outline-offset: 1px; }
.gomoku-controls { display: flex; gap: .5rem; align-items: center; }
.gomoku-controls input[type="range"] { flex: 1; }
.gomoku-legend { font-size: .85rem; opacity: .8; }
`;

const STYLE_ID = "gomoku-board-style";

function ensureStyle(doc) {
  if (doc.getElementById(STYLE_ID)) return;
  const el = doc.createElement("style");
  el.id = STYLE_ID;
  el.textContent = STYLE;
  doc.head.append(el);
}

/** The stone at [r][c] after `upto` plies, or "" for empty.
 *
 * `upto === null` means "the final position", which the judge already
 * computed -- using it avoids replaying 200 moves to draw a board nobody is
 * scrubbing through.
 */
/** The board's own cell values are "b" / "w"; the CSS classes are
 * "black" / "white". Translating here keeps the two vocabularies in one
 * place -- the replay path below already speaks in colours, and the final
 * position must speak the same language or only one of them draws. */
const CELL_COLOUR = { b: "black", w: "white" };

function stoneAt(board, moves, upto, r, c) {
  if (upto === null) return CELL_COLOUR[board[r][c]] || "";
  // Replay: walk the first `upto` plies and take the last one at this point.
  // `findIndex` only finds the first placement, and a point can only be
  // played once, so the index *is* the ply number.
  for (let i = Math.min(upto, moves.length) - 1; i >= 0; i -= 1) {
    const [mr, mc] = moves[i];
    if (mr === r && mc === c) return i % 2 === 0 ? "black" : "white";
  }
  return "";
}

/** A sentence for a machine-readable end reason.
 *
 * The vocabulary belongs to this pack's judge, so the translation lives here
 * too -- the platform forwards `endReason` without knowing what it means.
 * Unknown reasons are shown verbatim: a new reason in the judge should appear
 * as itself, not as "未知".
 */
const END_TEXT = {
  "five_in_a_row": "五连",
  "board_full": "棋盘下满，平局",
  "illegal_move": "落子非法",
  "forfeit:passed": "未满盘时 pass",
  "forfeit:died": "程序退出",
  "forfeit:unreadable": "输出无法解析",
  "foul:overline": "长连（禁手）",
  "foul:forbidden": "禁手",
  "reversed:five": "连成五子（反转规则：判负）",
  "reversed:overline": "长连（反转规则：判负）",
  "reversed:foul": "禁手（反转规则：判负）",
};

const STATUS_TEXT = {
  "cpu_exceeded": "超出 CPU 时间",
  "mem_exceeded": "超出内存",
  "wall_exceeded": "墙钟超时",
  "nonzero_exit": "异常退出",
  "signaled": "被信号终止",
  "killed": "被终止",
};

function metaRow(data, options, doc) {
  const wrap = doc.createElement("div");
  wrap.className = "gomoku-meta";
  let note = null;

  const add = (label, value) => {
    const span = doc.createElement("span");
    span.append(label + " ");
    const strong = doc.createElement("strong");
    strong.textContent = value;
    span.append(strong);
    wrap.append(span);
  };

  const names = options.players;
  const side = (label) => (names ? names[label] : label);

  add("黑", side(data.black));
  add("白", side(data.black === "a" ? "b" : "a"));

  if (data.foul) add("判罚", data.foul);

  if (data.endReason) {
    add("结束", END_TEXT[data.endReason] || data.endReason);
  }
  // A violation is the one thing a spectator must not miss: the game did not
  // end by play, it ended because a program failed. `deathStatus` says how,
  // `detail` says where.
  if (data.violator) {
    add("违规", side(data.violator));
    if (data.deathStatus) {
      add("原因", STATUS_TEXT[data.deathStatus] || data.deathStatus);
    }
    if (data.detail) note = data.detail;
  }
  // The detail line belongs under the board, not inside the header; the
  // caller places it. A property rather than a second return value keeps
  // this a plain builder.
  wrap.detailNote = note;
  return wrap;
}

/**
 * Render one finished game from the judge's `data`.
 *
 * `options.replay` adds a slider that walks the game move by move. Without
 * it the board shows the final position -- which is what `data.board` is, so
 * the common case does no replay work.
 *
 * `options.players` is an optional `{a: username, b: username}`; without it
 * the header names the sides, not the people.
 */
export function render(data, options = {}) {
  const doc = options.document || globalThis.document;
  ensureStyle(doc);

  const size = Array.isArray(data.board) ? data.board.length : 0;
  const moves = Array.isArray(data.moves) ? data.moves : [];

  const wrap = doc.createElement("div");
  wrap.className = "gomoku-wrap";
  const meta = metaRow(data, options, doc);
  wrap.append(meta);

  const boardEl = doc.createElement("div");
  boardEl.className = "gomoku-board";
  boardEl.style.gridTemplateColumns = `repeat(${size}, 1fr)`;
  boardEl.style.gridTemplateRows = `repeat(${size}, 1fr)`;

  const stones = [];
  for (let r = 0; r < size; r += 1) {
    for (let c = 0; c < size; c += 1) {
      const cell = doc.createElement("div");
      cell.className = "gomoku-cell";
      if (c === size - 1) cell.classList.add("last-col");
      if (r === size - 1) cell.classList.add("last-row");
      const stone = doc.createElement("div");
      stone.className = "gomoku-stone";
      stone.hidden = true;
      cell.append(stone);
      boardEl.append(cell);
      stones.push(stone);
    }
  }

  const paint = (upto) => {
    const last = upto === null ? moves.length - 1 : upto - 1;
    const lastPoint = last >= 0 && last < moves.length ? moves[last] : null;
    stones.forEach((stone, i) => {
      const r = Math.floor(i / size);
      const c = i % size;
      const colour = stoneAt(data.board, moves, upto, r, c);
      stone.hidden = !colour;
      stone.className = "gomoku-stone"
        + (colour ? ` ${colour}` : "")
        + (lastPoint && lastPoint[0] === r && lastPoint[1] === c
            ? " latest" : "");
    });
  };

  wrap.append(boardEl);

  if (meta.detailNote) {
    const note = doc.createElement("div");
    note.className = "gomoku-legend";
    note.textContent = meta.detailNote;
    wrap.append(note);
  }

  if (options.replay && moves.length) {
    const controls = doc.createElement("div");
    controls.className = "gomoku-controls";
    const slider = doc.createElement("input");
    slider.type = "range";
    slider.min = "0";
    slider.max = String(moves.length);
    slider.value = String(moves.length);
    const label = doc.createElement("span");
    label.className = "gomoku-legend";

    const update = () => {
      const upto = Number(slider.value);
      paint(upto === moves.length ? null : upto);
      label.textContent = upto === moves.length
        ? `终局 · ${moves.length} 手`
        : `第 ${upto} 手`;
    };
    slider.addEventListener("input", update);
    controls.append(slider, label);
    wrap.append(controls);
    update();
  } else {
    paint(null);
  }

  return wrap;
}