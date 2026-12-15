// The Music Studio effect language: a typed subset of JavaScript that an
// agent writes and the studio compiles to a per-pixel renderer. A program
// defines constants and functions, then places clips on the song:
//
//   title("Afterimage");
//   const dusk = gradient("#120024", "#ff3d7f", "#ffd27a");
//   const ring = (age, w) => bell((dist(centre("bars")) - age * 1.8) / w) * exp(-2.5 * age);
//   clip(32, 64, dusk(ring(since("snare"), 0.12)) + self(-0.4) * 0.9, { on: "room" });
//
// Values are numbers, vectors (colours and positions, three components),
// gradients and string literals. Operators work on numbers and broadcast over
// vectors. There are no loops, assignment, objects at pixel time or globals,
// so a program always terminates and renders the same frames every time.
// Compilation reports the first error with its line and column.

export class FxError extends Error {}

const PUNCT = [
  "===", "!==", "=>", "<=", ">=", "==", "!=", "&&", "||", "**",
  "(", ")", "[", "]", "{", "}", ",", ";", ":", ".", "?",
  "+", "-", "*", "/", "%", "<", ">", "!", "=",
];
const KEYWORDS = new Set(["const", "return", "if", "else"]);
// JavaScript words the language leaves out, with what to use instead.
const OUTSIDE = {
  for: "repeat with sum, maxOf or minOf",
  while: "repeat with sum, maxOf or minOf",
  do: "repeat with sum, maxOf or minOf",
  let: "use const; values never change",
  var: "use const; values never change",
  function: "define functions with const name = (a, b) => ...",
  class: "define functions with const",
  new: "write values directly",
  this: "use the pixel and frame names such as p, u, t and beat",
  import: "the library is always available",
  export: "everything top-level is visible",
  switch: "use ternaries or if/else return",
  try: "errors are reported when the show compiles",
  typeof: "values have fixed types",
  await: "everything is synchronous",
  async: "everything is synchronous",
  yield: "everything is synchronous",
  delete: "values never change",
  in: "use on(\"group\")",
  of: "repeat with sum, maxOf or minOf",
  true: "use 1",
  false: "use 0",
  null: "use 0 or BLACK",
  undefined: "use 0 or BLACK",
};
const IDENT = /[A-Za-z_][A-Za-z0-9_]*/y;
const NUMBER = /(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/y;

function locate(source, pos) {
  let line = 1,
    col = 1;
  for (let i = 0; i < pos && i < source.length; i++)
    if (source[i] === "\n") (line++, (col = 1));
    else col++;
  return [line, col];
}

function fail(unit, pos, message) {
  const [line, col] = locate(unit.source, pos);
  throw new FxError(`${unit.name} ${line}:${col}: ${message}`);
}

function tokenize(unit) {
  const src = unit.source,
    out = [];
  let i = 0,
    doc = [];
  while (i < src.length) {
    const c = src[i];
    if (c === " " || c === "\t" || c === "\r" || c === "\n") {
      i++;
      continue;
    }
    if (src.startsWith("//", i)) {
      const end = src.indexOf("\n", i);
      const text = src.slice(i, end < 0 ? src.length : end);
      if (text.startsWith("///")) doc.push(text.slice(3).trim());
      i = end < 0 ? src.length : end;
      continue;
    }
    if (src.startsWith("/*", i)) {
      const end = src.indexOf("*/", i + 2);
      if (end < 0) fail(unit, i, "unterminated comment");
      i = end + 2;
      continue;
    }
    const token = { pos: i, doc: doc.length ? doc.join(" ") : undefined };
    doc = [];
    NUMBER.lastIndex = i;
    IDENT.lastIndex = i;
    let m;
    if (/[0-9.]/.test(c) && (m = NUMBER.exec(src))) {
      Object.assign(token, { type: "num", value: Number(m[0]) });
      i += m[0].length;
    } else if ((m = IDENT.exec(src))) {
      if (Object.hasOwn(OUTSIDE, m[0]))
        fail(unit, i, `'${m[0]}' is not part of the effect language; ${OUTSIDE[m[0]]}`);
      Object.assign(token, {
        type: KEYWORDS.has(m[0]) ? "kw" : "id",
        value: m[0],
      });
      i += m[0].length;
    } else if (c === '"' || c === "'") {
      let j = i + 1,
        value = "";
      while (j < src.length && src[j] !== c) {
        if (src[j] === "\n") fail(unit, i, "unterminated string");
        if (src[j] === "\\") j++;
        value += src[j++];
      }
      if (j >= src.length) fail(unit, i, "unterminated string");
      Object.assign(token, { type: "str", value });
      i = j + 1;
    } else {
      const p = PUNCT.find((s) => src.startsWith(s, i));
      if (!p) fail(unit, i, `unexpected character '${c}'`);
      Object.assign(token, {
        type: "p",
        value: p === "===" ? "==" : p === "!==" ? "!=" : p,
      });
      i += p.length;
    }
    out.push(token);
  }
  out.push({ type: "eof", pos: src.length, value: "end of program" });
  return out;
}

const AXES = { x: 0, y: 1, z: 2, r: 0, g: 1, b: 2 };
const TIME_FUNCTIONS = { sec: 1, start: 1, end: 1, drop: 1, build: 1 };
const PREC = {
  "||": 1,
  "&&": 2,
  "==": 3,
  "!=": 3,
  "<": 4,
  ">": 4,
  "<=": 4,
  ">=": 4,
  "+": 5,
  "-": 5,
  "*": 6,
  "/": 6,
  "%": 6,
};

function parse(unit) {
  const tokens = tokenize(unit);
  let k = 0;
  const peek = (o = 0) => tokens[k + o];
  const is = (value, o = 0) =>
    (peek(o).type === "p" || peek(o).type === "kw") && peek(o).value === value;
  const next = () => tokens[k++];
  const expect = (value) => {
    if (!is(value))
      fail(unit, peek().pos, `expected '${value}' but found '${peek().value}'`);
    return next();
  };
  const ident = () => {
    const t = next();
    if (t.type !== "id")
      fail(unit, t.pos, `expected a name but found '${t.value}'`);
    return t;
  };
  const semi = () => is(";") && next();

  function arrowAhead() {
    if (peek().type === "id" && is("=>", 1)) return true;
    if (!is("(")) return false;
    let depth = 0;
    for (let j = k; j < tokens.length; j++) {
      const t = tokens[j];
      if (t.type === "p" && t.value === "(") depth++;
      if (t.type === "p" && t.value === ")" && --depth === 0)
        return tokens[j + 1].type === "p" && tokens[j + 1].value === "=>";
      if (t.type === "eof") return false;
    }
    return false;
  }

  function arrow() {
    const pos = peek().pos,
      params = [];
    if (peek().type === "id") params.push({ name: next().value });
    else {
      expect("(");
      while (!is(")")) {
        const name = ident();
        const param = { name: name.value, pos: name.pos };
        if (is("=")) (next(), (param.default = expression()));
        params.push(param);
        if (!is(")")) expect(",");
      }
      next();
    }
    expect("=>");
    const body = is("{") ? block() : expression();
    return { type: "arrow", pos, params, body };
  }

  function block() {
    const pos = expect("{").pos,
      body = [];
    while (!is("}")) body.push(statement());
    next();
    return { type: "block", pos, body };
  }

  function statement() {
    const t = peek();
    if (is("const")) {
      next();
      const name = ident();
      expect("=");
      const init = expression();
      semi();
      return { type: "const", pos: name.pos, name: name.value, init };
    }
    if (is("return")) {
      next();
      const arg = expression();
      semi();
      return { type: "return", pos: t.pos, arg };
    }
    if (is("if")) {
      next();
      expect("(");
      const test = expression();
      expect(")");
      const then = is("{") ? block() : statement();
      let otherwise;
      if (is("else")) (next(), (otherwise = is("{") ? block() : statement()));
      return { type: "if", pos: t.pos, test, then, otherwise };
    }
    fail(unit, t.pos, `expected const, if or return but found '${t.value}'`);
  }

  function expression() {
    if (arrowAhead()) return arrow();
    const test = binary(0);
    if (!is("?")) return test;
    const pos = next().pos;
    const then = expression();
    expect(":");
    return { type: "cond", pos, test, then, otherwise: expression() };
  }

  function binary(min) {
    let left = unary();
    for (;;) {
      const t = peek();
      const prec = t.type === "p" ? PREC[t.value] : undefined;
      if (!prec || prec <= min) return left;
      next();
      left = { type: "bin", pos: t.pos, op: t.value, left, right: binary(prec) };
    }
  }

  function unary() {
    const t = peek();
    if (t.type === "p" && ["-", "+", "!"].includes(t.value)) {
      next();
      return { type: "un", pos: t.pos, op: t.value, arg: unary() };
    }
    const base = postfix();
    if (is("**")) {
      const pos = next().pos;
      return { type: "bin", pos, op: "**", left: base, right: unary() };
    }
    return base;
  }

  function postfix() {
    let node = primary();
    for (;;) {
      if (is("(")) {
        next();
        const args = [];
        while (!is(")")) {
          args.push(expression());
          if (!is(")")) expect(",");
        }
        next();
        node = { type: "call", pos: node.pos, callee: node, args };
      } else if (is(".")) {
        next();
        const prop = ident();
        node = { type: "member", pos: prop.pos, object: node, prop: prop.value };
      } else return node;
    }
  }

  function primary() {
    const t = peek();
    if (t.type === "num") return (next(), { type: "num", pos: t.pos, value: t.value });
    if (t.type === "str") return (next(), { type: "str", pos: t.pos, value: t.value });
    if (t.type === "id") return (next(), { type: "id", pos: t.pos, name: t.value });
    if (is("(")) {
      next();
      const inner = expression();
      expect(")");
      return inner;
    }
    if (is("[")) {
      next();
      const items = [];
      while (!is("]")) {
        items.push(expression());
        if (!is("]")) expect(",");
      }
      next();
      return { type: "vec", pos: t.pos, items };
    }
    if (is("{")) {
      next();
      const props = [];
      while (!is("}")) {
        const key = next();
        if (key.type !== "id" && key.type !== "str")
          fail(unit, key.pos, "expected an option name");
        expect(":");
        props.push({ key: key.value, pos: key.pos, value: expression() });
        if (!is("}")) expect(",");
      }
      next();
      return { type: "obj", pos: t.pos, props };
    }
    fail(unit, t.pos, `unexpected '${t.value}'`);
  }

  const body = [];
  while (peek().type !== "eof") {
    const doc = peek().doc;
    if (is("const")) {
      const stmt = statement();
      stmt.doc = doc;
      body.push(stmt);
    } else {
      const pos = peek().pos;
      body.push({ type: "expr", pos, expr: expression() });
      semi();
    }
  }
  return body.map((node) => ({ ...node, unit }));
}

// Types: "num", "vec", "grad", "bool" is folded into num, and string
// literals { str: value }. Functions are not values.
const NUM = "num",
  VEC = "vec",
  GRAD = "grad";
const typeName = (t) =>
  t === NUM
    ? "a number"
    : t === VEC
      ? "a vector/colour"
      : t === GRAD
        ? "a gradient"
        : typeof t === "object" && "str" in t
          ? "a string"
          : "a function";
const isStr = (t) => typeof t === "object" && t !== null && "str" in t;

// Pixel and frame context. Kind decides where a name may be used.
const CONTEXT = {
  p: [VEC, "pixel", "pixel position in metres: +x lounge to kitchen, +y up, +z windows/dining to bars/counter"],
  x: [NUM, "pixel", "pixel x in metres"],
  y: [NUM, "pixel", "pixel height in metres"],
  z: [NUM, "pixel", "pixel z in metres"],
  rx: [NUM, "pixel", "x across the room, 0 (lounge) to 1 (kitchen)"],
  ry: [NUM, "pixel", "height across the room, 0 lowest LED to 1 highest"],
  rz: [NUM, "pixel", "depth across the room, 0 windows/dining to 1 bars/counter"],
  u: [NUM, "pixel", "position along its fixture in pixel order, 0 to 1 (bars run bottom to top)"],
  i: [NUM, "pixel", "pixel index within its fixture"],
  n: [NUM, "pixel", "pixel count of its fixture"],
  f: [NUM, "pixel", "fixture index"],
  t: [NUM, "frame", "song time in seconds"],
  beat: [NUM, "frame", "fractional beat index (beat 0 is the first detected beat)"],
  ph: [NUM, "frame", "phase within the current beat, 0 to 1"],
  bar: [NUM, "frame", "fractional bar index (from downbeats, else four beats a bar)"],
  bph: [NUM, "frame", "phase within the current bar, 0 to 1"],
  sec: [NUM, "frame", "current section index"],
  sp: [NUM, "frame", "progress through the current section, 0 to 1"],
  dt: [NUM, "frame", "seconds per frame"],
  ct: [NUM, "clip", "seconds since the clip started"],
  cb: [NUM, "clip", "beats since the clip started"],
  cp: [NUM, "clip", "progress through the clip, 0 to 1"],
  cl: [NUM, "clip", "clip length in beats"],
};

const CONSTANTS = {
  PI: [NUM, "Math.PI"],
  TAU: [NUM, "(2*Math.PI)"],
  ACROSS: [VEC, "[1,0,0]"],
  UP: [VEC, "[0,1,0]"],
  DEPTH: [VEC, "[0,0,1]"],
  BLACK: [VEC, "[0,0,0]"],
  WHITE: [VEC, "[1,1,1]"],
};

// Componentwise maths: num -> num or vec -> vec, broadcasting numbers.
const UNARY_MATH = {
  abs: "Math.abs", sign: "Math.sign", floor: "Math.floor", ceil: "Math.ceil",
  round: "Math.round", sqrt: "$sqrt", exp: "Math.exp", log: "$log",
  sin: "Math.sin", cos: "Math.cos", tan: "Math.tan", asin: "$asin",
  acos: "$acos", atan: "Math.atan", fract: "$fract", tri: "$tri", saw: "$fract",
  sqr: "$sqr", wave: "$wave", bell: "$bell", sat: "$sat",
};
const BINARY_MATH = { min: "Math.min", max: "Math.max", pow: "$pow", mod: "$mod", step: "$step" };

// Builtins with fixed signatures. args lists accepted type patterns; a
// trailing "?" marks an optional argument. Each returns a code generator.
const DOCS = {
  "abs sign floor ceil round sqrt exp log sin cos tan asin acos atan": "maths on numbers or componentwise on vectors",
  fract: "x - floor(x)",
  tri: "triangle wave, 0 at 0 and 1 at 0.5, period 1",
  saw: "sawtooth, same as fract",
  sqr: "square wave, 1 for the first half of each period",
  wave: "0.5 + 0.5 * cos(2π x): 1 at whole numbers, period 1",
  bell: "exp(-x²): 1 at 0, a soft pulse shape",
  sat: "clamp to 0..1",
  "min max pow mod step": "componentwise; step(edge, x) is 1 when x >= edge",
  "atan2(y, x)": "angle in radians",
  "clamp(x, lo = 0, hi = 1)": "componentwise",
  "mix(a, b, t)": "a + (b - a) * t, componentwise",
  "smoothstep(e0, e1, x)": "smooth 0..1 ramp",
  "vec(x, y, z) / [x, y, z] / rgb(r, g, b)": "make a vector; components .x .y .z or .r .g .b",
  "dot(a, b) length(v) normalize(v) cross(a, b)": "vector maths",
  "dist(a, b = p)": "metres between two points, from the pixel by default",
  "luma(c)": "perceived brightness of a colour",
  'hex("#rrggbb")': "a colour",
  "hsv(h, s, v)": "colour from hue (turns, 0..1), saturation and value",
  "oklch(l, c, h)": "perceptual colour: lightness 0..1, chroma 0..0.37, hue in turns",
  "hue(c, turns) saturate(c, amount) gray(c)": "shift hue, scale saturation, desaturate",
  'gradient(c1, c2, ...) / cyclic(c1, c2, ...)': "a gradient called like g(x) for x in 0..1, mixed in OKLab; cyclic wraps; stops may be colours or hex strings",
  "noise(x, y?, z?) / noise(v)": "smooth gradient noise, 0..1",
  "fbm(v, octaves = 4)": "fractal noise, 0..1",
  "hash(a, b?, c?)": "deterministic pseudo-random 0..1",
  'env("name", ago = 0)': "loudness envelope 0..1 (vocals, bass, drums, other, all, plus any dense signals); ago reads it that many seconds earlier (0 to 4, may vary per pixel)",
  'since("event") until("event")': "seconds since the last / until the next event (1000 when none)",
  'count("event")': "events since the clip started",
  'strength("event")': "strength 0..1 of the last event",
  'label("chorus")': "1 when the current section has this label",
  'on("group", ...)': "1 when the pixel belongs to any of these groups or fixtures (also on([...]))",
  'centre("group")': "centre of a group or fixture in metres",
  "prev(k = 0)": "this pixel's colour in the previous frame of the whole room; k reads k pixels along the fixture (fractional values interpolate)",
  "self(k = 0)": "like prev but this clip's own previous output, for trails and feedback",
  "sum(n, (k) => ...) maxOf(n, ...) minOf(n, ...)": "combine n copies (n a whole number up to 64), k from 0 to n-1",
};

class Compiler {
  constructor({ groups, centres, envs, events }) {
    this.groups = groups;
    this.centres = centres;
    this.envs = envs;
    this.events = events;
    this.top = new Map(); // name -> { kind: "fn" | "const", ... }
    this.functions = new Map(); // specialization key -> { name, ret }
    this.emitted = [];
    this.constants = [];
    this.slots = new Map(); // slot name -> { kind, arg }
    this.used = new Set(); // context names used at pixel or frame time
    this.prev = false;
    this.selfUse = false;
    this.memories = []; // per call-site memory: the clip that owns it
    this.owner = undefined;
    this.clipIndex = -1;
    this.stack = [];
    this.counter = 0;
  }

  error(node, message) {
    fail(node.unit ?? this.unit, node.pos, message);
  }

  // Does a top-level function use self(), directly or through calls?
  remembers(def, seen = new Set()) {
    if (def.remembers !== undefined) return def.remembers;
    if (seen.has(def.name)) return false;
    seen.add(def.name);
    let found = false;
    walk(def.node.body, (node) => {
      if (found || node.type !== "call" || node.callee.type !== "id") return;
      const name = node.callee.name;
      if (name === "self") found = true;
      const top = this.top.get(name);
      if (top?.kind === "fn" && this.remembers(top, seen)) found = true;
    });
    def.remembers = found;
    return found;
  }

  usesSelfDirectly(body) {
    let found = false;
    walk(body, (node) => {
      if (node.type === "call" && node.callee.type === "id" && node.callee.name === "self") found = true;
    });
    return found;
  }

  slot(kind, arg) {
    for (const [name, s] of this.slots) if (s.kind === kind && s.arg === arg) return name;
    const name = `s_${kind}_${this.slots.size}`;
    this.slots.set(name, { kind, arg });
    return name;
  }

  lookupGroup(node, name) {
    if (!Object.hasOwn(this.groups, name))
      this.error(
        node,
        `unknown group '${name}'; choose ${Object.keys(this.groups).join(", ")}`,
      );
    return name;
  }

  // Resolve a name inside a scope chain.
  resolve(node, scope) {
    const { name } = node;
    for (let s = scope; s; s = s.parent)
      if (s.vars.has(name)) return s.vars.get(name);
    if (Object.hasOwn(CONTEXT, name)) {
      const [type, kind] = CONTEXT[name];
      if (scope?.constOnly)
        this.error(
          node,
          `'${name}' changes over time or space, so a top-level constant cannot use it; make '${scope.constOnly}' a function`,
        );
      this.used.add(name);
      return { type, js: `c_${name}`, kind };
    }
    if (Object.hasOwn(CONSTANTS, name)) {
      const [type, js] = CONSTANTS[name];
      return { type, js };
    }
    const top = this.top.get(name);
    if (top?.kind === "const") return { type: top.type, js: top.js };
    if (top?.kind === "fn")
      this.error(node, `'${name}' is a function; call it as ${name}(...)`);
    this.error(node, `unknown name '${name}'${suggest(name, this.names(scope))}`);
  }

  names(scope) {
    const all = [
      ...Object.keys(CONTEXT),
      ...Object.keys(CONSTANTS),
      ...this.top.keys(),
      ...BUILTIN_NAMES,
    ];
    for (let s = scope; s; s = s.parent) all.push(...s.vars.keys());
    return all;
  }

  declare(scope, node, name, value) {
    if (this.taken(name, scope))
      this.error(node, `'${name}' is already defined; choose another name`);
    scope.vars.set(name, value);
  }

  // Locals and parameters may shadow anything outside their function, as in
  // JavaScript (natural names like length, count or floor collided too often);
  // calling a shadowed builtin then reports that the name is a value.
  // Top-level definitions may shadow nothing.
  taken(name, scope, local = true) {
    for (let s = scope; s; s = s.parent) if (s.vars.has(name)) return true;
    if (local) return false;
    return (
      BUILTIN_NAMES.has(name) ||
      Object.hasOwn(CONTEXT, name) ||
      Object.hasOwn(CONSTANTS, name) ||
      this.top.has(name)
    );
  }

  // Compile an expression. Returns { type, js, constant }.
  expr(node, scope) {
    switch (node.type) {
      case "num":
        return { type: NUM, js: `(${node.value})`, constant: true };
      case "str":
        return { type: { str: node.value }, js: "undefined", constant: true };
      case "id": {
        const v = this.resolve(node, scope);
        return { ...v, constant: v.constant ?? !v.kind };
      }
      case "vec": {
        if (node.items.length !== 3)
          this.error(node, "vectors have exactly three components");
        const items = node.items.map((n) => this.number(n, scope, "a vector component"));
        return this.hoist({
          type: VEC,
          js: `[${items.map((i) => i.js).join(",")}]`,
          constant: items.every((i) => i.constant),
        });
      }
      case "un": {
        const a = this.expr(node.arg, scope);
        if (node.op === "!") {
          this.expectType(node.arg, a, NUM, "'!'");
          return { type: NUM, js: `(!${a.js}?1:0)`, constant: a.constant };
        }
        if (a.type !== NUM && a.type !== VEC)
          this.error(node, `cannot negate ${typeName(a.type)}`);
        if (node.op === "+") return a;
        return {
          type: a.type,
          js: a.type === NUM ? `(-${a.js})` : `$neg(${a.js})`,
          constant: a.constant,
        };
      }
      case "bin":
        return this.binary(node, scope);
      case "cond": {
        const test = this.number(node.test, scope, "a condition");
        const [a, b] = this.unify(
          node,
          this.expr(node.then, scope),
          this.expr(node.otherwise, scope),
        );
        return {
          type: a.type,
          js: `(${test.js}?${a.js}:${b.js})`,
          constant: test.constant && a.constant && b.constant,
        };
      }
      case "member": {
        const v = this.expr(node.object, scope);
        const index = Object.hasOwn(AXES, node.prop) ? AXES[node.prop] : undefined;
        if (v.type !== VEC || index === undefined)
          this.error(node, `'.${node.prop}' needs a vector and one of x, y, z, r, g, b`);
        return { type: NUM, js: `${v.js}[${index}]`, constant: v.constant };
      }
      case "call":
        return this.call(node, scope);
      case "arrow":
        this.error(node, "functions are defined with top-level const, or passed to sum, maxOf or minOf");
        break;
      case "obj":
        this.error(node, "options objects belong only in clip(...)");
    }
    this.error(node, "unsupported expression");
  }

  // Move constant vectors and colours out of the pixel loop.
  hoist(result) {
    if (!result.constant || /^c_/.test(result.js)) return result;
    const name = `k${this.constants.length}`;
    this.constants.push(`const ${name}=${result.js};`);
    return { ...result, js: name };
  }

  number(node, scope, what) {
    const r = this.expr(node, scope);
    this.expectType(node, r, NUM, what);
    return r;
  }

  expectType(node, r, type, what) {
    if (r.type !== type)
      this.error(node, `${what} must be ${typeName(type)}, not ${typeName(r.type)}`);
  }

  unify(node, a, b) {
    if (a.type === b.type && (a.type === NUM || a.type === VEC)) return [a, b];
    const promote = (r) => ({ type: VEC, js: `$v(${r.js})`, constant: r.constant });
    if (a.type === NUM && b.type === VEC) return [promote(a), b];
    if (a.type === VEC && b.type === NUM) return [a, promote(b)];
    if (a.type === GRAD && b.type === GRAD) return [a, b];
    this.error(node, `branches give ${typeName(a.type)} and ${typeName(b.type)}`);
  }

  binary(node, scope) {
    const a = this.expr(node.left, scope),
      b = this.expr(node.right, scope),
      op = node.op,
      constant = a.constant && b.constant;
    for (const [side, r] of [
      [node.left, a],
      [node.right, b],
    ])
      if (r.type !== NUM && r.type !== VEC)
        this.error(side, `'${op}' cannot use ${typeName(r.type)}`);
    if (["+", "-", "*", "/", "%", "**"].includes(op)) {
      if (a.type === NUM && b.type === NUM) {
        const js = op === "%" ? `$mod(${a.js},${b.js})` : `(${a.js}${op}${b.js})`;
        return { type: NUM, js, constant };
      }
      const shape = (a.type === NUM ? "N" : "V") + (b.type === NUM ? "N" : "V");
      const fn = { "+": "$add", "-": "$sub", "*": "$mul", "/": "$div" }[op];
      const js = fn ? `${fn}${shape}(${a.js},${b.js})` : `${op === "%" ? "$vmod" : "$vpow"}(${a.js},${b.js})`;
      return this.hoist({ type: VEC, js, constant });
    }
    if (a.type !== NUM || b.type !== NUM)
      this.error(node, `'${op}' compares numbers; use luma(c) or c.r for colours`);
    const js = {
      "&&": `(${a.js}&&${b.js})`,
      "||": `(${a.js}||${b.js})`,
      "==": `(${a.js}===${b.js}?1:0)`,
      "!=": `(${a.js}!==${b.js}?1:0)`,
    }[op] ?? `(${a.js}${op}${b.js}?1:0)`;
    return { type: NUM, js, constant };
  }

  literal(node, args, i, what) {
    const arg = args[i];
    if (!arg) this.error(node, `${what} is required`);
    return arg;
  }

  stringArg(node, scope, args, i, what) {
    const arg = args[i];
    if (!arg) this.error(node, `${what} is required`);
    const r = this.expr(arg, scope);
    if (!isStr(r.type)) this.error(arg, `${what} must be a string literal such as "drums"`);
    return r.type.str;
  }

  arity(node, args, min, max, name) {
    if (args.length < min || args.length > max)
      this.error(
        node,
        `${name} takes ${min === max ? min : `${min} to ${max}`} argument${max === 1 ? "" : "s"}, not ${args.length}`,
      );
  }

  call(node, scope) {
    const { callee, args } = node;
    if (callee.type !== "id") this.error(node, "only named functions can be called");
    const name = callee.name;
    for (let s = scope; s; s = s.parent)
      if (s.vars.has(name)) {
        const v = s.vars.get(name);
        if (v.type === GRAD) return this.gradientCall(node, v, args, scope);
        this.error(node, `'${name}' is ${typeName(v.type)}, not a function`);
      }
    const top = this.top.get(name);
    if (top?.kind === "fn") return this.userCall(node, top, args, scope);
    if (top?.kind === "const" && top.type === GRAD)
      return this.gradientCall(node, top, args, scope);
    if (top) this.error(node, `'${name}' is ${typeName(top.type)}, not a function`);
    const builtin = Object.hasOwn(BUILTINS, name) ? BUILTINS[name] : undefined;
    if (!builtin) this.error(node, `unknown function '${name}'${suggest(name, this.names(scope))}`);
    return builtin.call(this, node, args, scope);
  }

  gradientCall(node, g, args, scope) {
    this.arity(node, args, 1, 1, "a gradient");
    const x = this.number(args[0], scope, "a gradient position");
    return { type: VEC, js: `$grad(${g.js},${x.js})`, constant: false };
  }

  userCall(node, def, args, scope) {
    const params = def.node.params;
    const required = params.filter((p) => !p.default).length;
    if (params.slice(required).some((p) => !p.default) || params.findIndex((p) => p.default) >= 0 && params.slice(params.findIndex((p) => p.default)).some((p) => !p.default))
      this.error(def.node, "parameters with defaults must come last");
    this.arity(node, args, required, params.length, `'${def.name}'`);
    const values = params.map((p, i) =>
      i < args.length ? this.expr(args[i], scope) : this.expr(p.default, null),
    );
    for (const [i, v] of values.entries())
      if (![NUM, VEC, GRAD].includes(v.type) && !isStr(v.type))
        this.error(args[i] ?? node, `cannot pass ${typeName(v.type)}`);
    const remembers = this.remembers(def);
    const key =
      def.name +
      "(" +
      values.map((v) => (isStr(v.type) ? JSON.stringify(v.type.str) : v.type)).join(",") +
      ")" +
      // A function with memory gets its own copy, and memory, per call site.
      (remembers ? "@" + this.counter++ : "");
    let spec = this.functions.get(key);
    if (!spec) {
      if (this.stack.includes(def.name))
        this.error(node, `'${def.name}' calls itself; recursion is not allowed`);
      this.stack.push(def.name);
      const unit = this.unit;
      this.unit = def.unit;
      const name = `f_${def.name}_${this.counter++}`;
      const fnScope = { vars: new Map(), parent: null };
      const jsParams = [];
      for (const [i, p] of params.entries()) {
        if (this.taken(p.name, fnScope))
          this.error(def.node, `parameter '${p.name}' hides another name; rename it`);
        const v = values[i];
        if (isStr(v.type)) fnScope.vars.set(p.name, { type: v.type, js: "undefined", constant: true });
        else {
          fnScope.vars.set(p.name, { type: v.type, js: `a_${p.name}`, constant: false });
          jsParams.push(`a_${p.name}`);
        }
      }
      const outer = this.owner;
      if (remembers && this.usesSelfDirectly(def.node.body)) {
        this.owner = this.memories.length;
        this.memories.push(this.clipIndex);
      } else this.owner = undefined;
      const owner = this.owner;
      let { js, ret } = this.body(def.node.body, fnScope, def.name);
      this.unit = unit;
      this.owner = outer;
      if (owner !== undefined) {
        if (ret !== VEC) this.error(def.node, `'${def.name}' uses self(), so it must return a colour`);
        this.used.add("j");
        js = js.replace(/\u0001([^\u0001]*)\u0001/g, (_, v) => `$keep(${owner},c_j,${v})`);
      } else js = js.replace(/\u0001([^\u0001]*)\u0001/g, "$1");
      this.emitted.push(`function ${name}(${jsParams.join(",")}){${js}}`);
      spec = { name, ret };
      this.functions.set(key, spec);
      this.stack.pop();
    }
    const passed = values.filter((v) => !isStr(v.type)).map((v) => v.js);
    return { type: spec.ret, js: `${spec.name}(${passed.join(",")})`, constant: false };
  }

  // A function body: an expression or a block with const, if and return.
  body(body, scope, name) {
    if (body.type !== "block") {
      const r = this.expr(body, scope);
      if (r.type !== NUM && r.type !== VEC && r.type !== GRAD)
        this.error(body, `'${name}' must return a number, vector or gradient`);
      return { js: `return \u0001${r.js}\u0001;`, ret: r.type };
    }
    const returns = [];
    const marker = (i) => `\u0000${i}\u0000`;
    const walk = (node, scope) => {
      if (node.type === "block") {
        const inner = { vars: new Map(), parent: scope };
        let js = "",
          done = false;
        for (const stmt of node.body) {
          if (done) this.error(stmt, "unreachable code after return");
          const r = walk(stmt, inner);
          js += r.js;
          done = r.done;
        }
        return { js: `{${js}}`, done };
      }
      if (node.type === "const") {
        const r = this.expr(node.init, scope);
        if (isStr(r.type)) this.error(node, "constants cannot hold strings");
        const js = `l_${node.name}_${this.counter++}`;
        this.declare(scope, node, node.name, { type: r.type, js, constant: false });
        return { js: `const ${js}=${r.js};`, done: false };
      }
      if (node.type === "return") {
        const r = this.expr(node.arg, scope);
        returns.push({ node, r });
        return { js: `return ${marker(returns.length - 1)};`, done: true };
      }
      if (node.type === "if") {
        const test = this.number(node.test, scope, "an if condition");
        const a = walk(node.then, scope);
        const b = node.otherwise ? walk(node.otherwise, scope) : { js: "", done: false };
        return {
          js: `if(${test.js})${a.js}${b.js ? `else ${b.js}` : ""}`,
          done: a.done && b.done,
        };
      }
      this.error(node, "unsupported statement");
    };
    const { js, done } = walk(body, scope);
    if (!done) this.error(body, `'${name}' must return a value on every path`);
    let ret = returns[0].r.type;
    for (const { node, r } of returns.slice(1))
      ret = this.unify(node, { type: ret, js: "" }, r)[0].type;
    if (ret !== NUM && ret !== VEC && ret !== GRAD)
      this.error(body, `'${name}' must return a number, vector or gradient`);
    const out = js.replace(/\u0000(\d+)\u0000/g, (_, i) => {
      const r = returns[i].r;
      return `\u0001${ret === VEC && r.type === NUM ? `$v(${r.js})` : r.js}\u0001`;
    });
    return { js: out, ret };
  }
}

// Visit every node of an expression or block.
function walk(node, visit) {
  if (!node || typeof node !== "object") return;
  if (Array.isArray(node)) return node.forEach((n) => walk(n, visit));
  if (node.type) visit(node);
  for (const key of ["left", "right", "arg", "test", "then", "otherwise", "callee", "object", "init", "body", "items", "args", "props", "value", "default", "params"])
    if (key in node) walk(node[key], visit);
}

function suggest(name, names) {
  let best,
    score = 3;
  for (const candidate of new Set(names)) {
    const d = distance(name, candidate);
    if (d < score) (score = d), (best = candidate);
  }
  return best ? `; did you mean '${best}'?` : "";
}

function distance(a, b) {
  const row = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let prev = row[0]++;
    for (let j = 1; j <= b.length; j++) {
      const cur = row[j];
      row[j] = Math.min(row[j] + 1, row[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = cur;
    }
  }
  return row[b.length];
}

// Builtin implementations. Each receives (node, args, scope) with this bound
// to the compiler and returns { type, js, constant }.
function mathCall(fn, count) {
  return function (node, args, scope) {
    this.arity(node, args, count, count, node.callee.name);
    const values = args.map((a) => this.expr(a, scope));
    for (const [i, v] of values.entries())
      if (v.type !== NUM && v.type !== VEC)
        this.error(args[i], `${node.callee.name} needs numbers or vectors, not ${typeName(v.type)}`);
    const constant = values.every((v) => v.constant);
    if (values.every((v) => v.type === NUM))
      return { type: NUM, js: `${fn}(${values.map((v) => v.js).join(",")})`, constant };
    return this.hoist({
      type: VEC,
      js: `$cw${count}(${fn},${values.map((v) => v.js).join(",")})`,
      constant,
    });
  };
}

function typed(params, ret, js) {
  // params: list of types; "?" suffix optional with default js.
  return function (node, args, scope) {
    const required = params.filter((p) => !p.default).length;
    this.arity(node, args, required, params.length, node.callee.name);
    const values = params.map((p, i) => {
      if (i >= args.length) return { type: p.type, js: p.default, constant: true };
      const v = this.expr(args[i], scope);
      if (v.type !== p.type)
        this.error(args[i], `${node.callee.name} argument ${i + 1} must be ${typeName(p.type)}, not ${typeName(v.type)}`);
      return v;
    });
    const result = {
      type: ret,
      js: js(...values.map((v) => v.js)),
      constant: values.every((v) => v.constant),
    };
    return ret === NUM ? result : this.hoist(result);
  };
}

const num = (d) => ({ type: NUM, default: d });
const vec = (d) => ({ type: VEC, default: d });

const BUILTINS = {
  ...Object.fromEntries(Object.entries(UNARY_MATH).map(([k, fn]) => [k, mathCall(fn, 1)])),
  ...Object.fromEntries(Object.entries(BINARY_MATH).map(([k, fn]) => [k, mathCall(fn, 2)])),
  clamp(node, args, scope) {
    this.arity(node, args, 1, 3, "clamp");
    const full = [...args];
    const filled = [0, 1].map((d, i) => full[i + 1] ?? { type: "num", value: d, pos: node.pos, unit: node.unit });
    return mathCall("$clamp", 3).call(this, node, [full[0], ...filled], scope);
  },
  mix: mathCall("$mix", 3),
  smoothstep: mathCall("$smoothstep", 3),
  atan2: typed([num(), num()], NUM, (y, x) => `Math.atan2(${y},${x})`),
  vec: typed([num(), num(), num()], VEC, (a, b, c) => `[${a},${b},${c}]`),
  rgb: typed([num(), num(), num()], VEC, (a, b, c) => `[${a},${b},${c}]`),
  dot: typed([vec(), vec()], NUM, (a, b) => `$dot(${a},${b})`),
  length: typed([vec()], NUM, (a) => `$len(${a})`),
  normalize: typed([vec()], VEC, (a) => `$normalize(${a})`),
  cross: typed([vec(), vec()], VEC, (a, b) => `$cross(${a},${b})`),
  luma: typed([vec()], NUM, (a) => `$luma(${a})`),
  gray: typed([vec()], VEC, (a) => `$v($luma(${a}))`),
  hsv: typed([num(), num(), num()], VEC, (h, s, v) => `$hsv(${h},${s},${v})`),
  oklch: typed([num(), num(), num()], VEC, (l, c, h) => `$oklch(${l},${c},${h})`),
  hue: typed([vec(), num()], VEC, (c, h) => `$hue(${c},${h})`),
  saturate: typed([vec(), num()], VEC, (c, s) => `$saturate(${c},${s})`),
  dist(node, args, scope) {
    this.arity(node, args, 1, 2, "dist");
    const a = this.expr(args[0], scope);
    this.expectType(args[0], a, VEC, "dist's first point");
    let b;
    if (args[1]) {
      b = this.expr(args[1], scope);
      this.expectType(args[1], b, VEC, "dist's second point");
    } else {
      if (scope?.constOnly) this.error(node, "dist(a) measures from the pixel, so it cannot be constant");
      this.used.add("p");
      b = { js: "c_p", constant: false };
    }
    return { type: NUM, js: `$dist(${a.js},${b.js})`, constant: a.constant && b.constant };
  },
  hex(node, args, scope) {
    this.arity(node, args, 1, 1, "hex");
    const value = this.stringArg(node, scope, args, 0, "hex's colour");
    if (!/^#?[0-9a-f]{6}$/i.test(value)) this.error(args[0], `'${value}' is not a #rrggbb colour`);
    return { type: VEC, js: JSON.stringify(hexColour(value)), constant: true };
  },
  gradient: gradientBuiltin(false),
  cyclic: gradientBuiltin(true),
  noise(node, args, scope) {
    this.arity(node, args, 1, 3, "noise");
    const values = args.map((a) => this.expr(a, scope));
    if (values.length === 1 && values[0].type === VEC)
      return { type: NUM, js: `$noisev(${values[0].js})`, constant: false };
    for (const [i, v] of values.entries()) this.expectType(args[i], v, NUM, "noise's coordinates");
    const [a, b = { js: "0" }, c = { js: "0" }] = values;
    return { type: NUM, js: `$noise(${a.js},${b.js},${c.js})`, constant: false };
  },
  fbm(node, args, scope) {
    this.arity(node, args, 1, 2, "fbm");
    const v = this.expr(args[0], scope);
    this.expectType(args[0], v, VEC, "fbm's point");
    const octaves = args[1] ? this.constInt(args[1], scope, 1, 8, "fbm's octaves") : 4;
    return { type: NUM, js: `$fbm(${v.js},${octaves})`, constant: false };
  },
  hash(node, args, scope) {
    this.arity(node, args, 1, 3, "hash");
    const values = args.map((a) => this.number(a, scope, "hash's inputs"));
    const [a, b = { js: "0" }, c = { js: "0" }] = values;
    return { type: NUM, js: `$hash(${a.js},${b.js},${c.js})`, constant: values.every((v) => v.constant) };
  },
  env(node, args, scope) {
    this.arity(node, args, 1, 2, "env");
    const name = this.stringArg(node, scope, args, 0, "env's signal");
    if (!this.envs.includes(name))
      this.error(args[0], `unknown signal '${name}'; available: ${this.envs.join(", ")}`);
    if (args.length < 2) return this.frameValue(node, scope, "env", name);
    // An earlier value of the signal, read per pixel. The frame slot is still
    // registered so the show's used signals (what publish keeps) include it.
    if (scope?.constOnly) this.error(node, "env(...) changes over time, so a top-level constant cannot use it");
    this.slot("env", name);
    const ago = this.number(args[1], scope, "env's delay in seconds");
    return { type: NUM, js: `$envAt(${JSON.stringify(name)},${ago.js})`, constant: false };
  },
  since: eventBuiltin("since"),
  until: eventBuiltin("until"),
  count: eventBuiltin("count"),
  strength: eventBuiltin("strength"),
  label(node, args, scope) {
    this.arity(node, args, 1, 1, "label");
    const name = this.stringArg(node, scope, args, 0, "label's section label");
    return this.frameValue(node, scope, "label", name);
  },
  // on("bars"), on("windows", "dining") or on(["windows", "dining"]), as
  // clip options take them: 1 when the pixel is in any of the groups.
  on(node, args, scope) {
    if (args.length === 1 && args[0].type === "vec") args = args[0].items;
    if (!args.length) this.error(node, 'on needs a group, like on("bars")');
    if (scope?.constOnly) this.error(node, "on(...) depends on the pixel, so it cannot be constant");
    const indexes = args.map((arg, k) => {
      const name = this.lookupGroup(arg, this.stringArg(node, scope, args, k, "on's group"));
      return Object.keys(this.groups).indexOf(name);
    });
    this.used.add("j");
    const test = indexes.map((index) => `$G[${index}][c_j]`).join("||");
    return { type: NUM, js: `(${test}?1:0)`, constant: false };
  },
  centre(node, args, scope) {
    this.arity(node, args, 1, 1, "centre");
    const name = this.lookupGroup(args[0], this.stringArg(node, scope, args, 0, "centre's group"));
    return { type: VEC, js: JSON.stringify(this.centres[name].map((v) => Math.round(v * 1e4) / 1e4)), constant: true };
  },
  prev: memoryBuiltin("prev"),
  self: memoryBuiltin("self"),
  sum: reduceBuiltin("$sum"),
  maxOf: reduceBuiltin("$maxOf"),
  minOf: reduceBuiltin("$minOf"),
};
const BUILTIN_NAMES = new Set([...Object.keys(BUILTINS), "title", "clip", "sec", "start", "end", "drop", "build", "END"]);

Compiler.prototype.frameValue = function (node, scope, kind, arg) {
  if (scope?.constOnly)
    this.error(node, `${kind}(...) changes over time, so a top-level constant cannot use it`);
  return { type: NUM, js: this.slot(kind, arg), constant: false };
};

// The value of a literal arithmetic expression, or undefined. Evaluated on
// the parse tree: the studio page compiles under a policy without eval.
function literalNumber(node) {
  switch (node.type) {
    case "num":
      return node.value;
    case "id":
      return node.name === "PI" ? Math.PI : node.name === "TAU" ? 2 * Math.PI : undefined;
    case "un": {
      const a = literalNumber(node.arg);
      return a === undefined ? undefined : node.op === "-" ? -a : node.op === "+" ? a : undefined;
    }
    case "bin": {
      const a = literalNumber(node.left),
        b = literalNumber(node.right);
      if (a === undefined || b === undefined) return undefined;
      return { "+": a + b, "-": a - b, "*": a * b, "/": a / b, "%": a % b, "**": a ** b }[node.op];
    }
  }
  return undefined;
}

Compiler.prototype.constInt = function (node, scope, lo, hi, what) {
  this.number(node, scope, what);
  const value = literalNumber(node);
  if (value === undefined) this.error(node, `${what} must be a literal whole number`);
  if (!Number.isInteger(value) || value < lo || value > hi)
    this.error(node, `${what} must be a whole number from ${lo} to ${hi}`);
  return value;
};

function eventBuiltin(kind) {
  return function (node, args, scope) {
    this.arity(node, args, 1, 1, kind);
    const name = this.stringArg(node, scope, args, 0, `${kind}'s event`);
    if (!this.events.includes(name))
      this.error(args[0], `unknown event '${name}'; available: ${this.events.join(", ")}`);
    return this.frameValue(node, scope, kind, name);
  };
}

function memoryBuiltin(kind) {
  return function (node, args, scope) {
    this.arity(node, args, 0, 1, kind);
    if (scope?.constOnly) this.error(node, `${kind}() reads earlier frames, so it cannot be constant`);
    const k = args[0] ? this.number(args[0], scope, `${kind}'s offset`) : { js: "0" };
    this.used.add("j");
    if (kind === "prev") {
      this.prev = true;
      return { type: VEC, js: `$mem($prevBuf,c_j,${k.js})`, constant: false };
    }
    // Inside a function, self() is that call's own previous result.
    if (this.owner !== undefined)
      return { type: VEC, js: `$memr(${this.owner},c_j,${k.js})`, constant: false };
    this.selfUse = true;
    return { type: VEC, js: `$mem($selfBuf,c_j,${k.js})`, constant: false };
  };
}

function reduceBuiltin(fn) {
  return function (node, args, scope) {
    const name = node.callee.name;
    this.arity(node, args, 2, 2, name);
    // A constant count is checked now; any other is clamped to 0..64.
    const n = this.number(args[0], scope, `${name}'s count`);
    const count =
      literalNumber(args[0]) !== undefined
      ? this.constInt(args[0], scope, 1, 64, `${name}'s count`)
      : `Math.min(64,Math.max(0,Math.floor(${n.js})))`;
    const lambda = args[1];
    if (lambda.type !== "arrow" || lambda.params.length !== 1 || lambda.params[0].default)
      this.error(lambda, `${name} needs a function of one index, like (k) => ...`);
    const inner = { vars: new Map(), parent: scope };
    const param = lambda.params[0].name;
    const js = `a_${param}_${this.counter++}`;
    this.declare(inner, lambda, param, { type: NUM, js, constant: false });
    let { js: body, ret } = this.body(lambda.body, inner, name);
    body = body.replace(/\u0001([^\u0001]*)\u0001/g, "$1");
    if (ret === GRAD) this.error(lambda, `${name} combines numbers or colours`);
    if (fn !== "$sum" && ret !== NUM) this.error(lambda, `${name} compares numbers`);
    return { type: ret, js: `${fn}${ret === VEC ? "V" : ""}(${count},(${js})=>{${body}})`, constant: false };
  };
}

function gradientBuiltin(cyclic) {
  return function (node, args, scope) {
    if (args.length < 2) this.error(node, "a gradient needs at least two colours");
    if (args.length > 16) this.error(node, "a gradient takes at most sixteen colours");
    const stops = args.map((a) => {
      const r = this.expr(a, scope);
      if (isStr(r.type)) {
        if (!/^#?[0-9a-f]{6}$/i.test(r.type.str)) this.error(a, `'${r.type.str}' is not a #rrggbb colour`);
        return { js: JSON.stringify(hexColour(r.type.str)), constant: true };
      }
      this.expectType(a, r, VEC, "a gradient stop");
      return r;
    });
    return this.hoist({
      type: GRAD,
      js: `$gradient([${stops.map((s) => s.js).join(",")}],${cyclic})`,
      constant: stops.every((s) => s.constant),
    });
  };
}

export function hexColour(value) {
  const h = value.replace("#", "");
  return [0, 2, 4].map((i) => Math.round((parseInt(h.slice(i, i + 2), 16) / 255) * 1e4) / 1e4);
}

const BLENDS = ["screen", "add", "max", "multiply", "replace"];
const OPTIONS = ["on", "blend", "fade", "gain", "name"];

// Evaluate a constant beat-position expression for clip times.
function timeValue(c, node, timing) {
  switch (node.type) {
    case "num":
      return node.value;
    case "id":
      if (node.name === "END") return timing.last;
      c.error(node, `clip times are beat numbers or sec(), start(), end(), drop(), build() and END, not '${node.name}'`);
      break;
    case "un":
      if (node.op === "-") return -timeValue(c, node.arg, timing);
      break;
    case "bin":
      if (["+", "-", "*", "/"].includes(node.op)) {
        const a = timeValue(c, node.left, timing),
          b = timeValue(c, node.right, timing);
        return { "+": a + b, "-": a - b, "*": a * b, "/": a / b }[node.op];
      }
      break;
    case "call": {
      const name = node.callee.type === "id" && node.callee.name;
      const fn = name && Object.hasOwn(TIME_FUNCTIONS, name) ? timing[name] : undefined;
      if (typeof fn !== "function") break;
      if (node.args.length !== 1) c.error(node, `${name}(...) takes one number`);
      const value = timeValue(c, node.args[0], timing);
      const result = fn(value);
      if (result === undefined) c.error(node, `${name}(${value}) does not exist in this song`);
      return result;
    }
  }
  c.error(node, "clip times are beat numbers or sec(), start(), end(), drop(), build() and END");
}

function constantValue(c, node, what) {
  if (node.type === "num" || node.type === "str") return node.value;
  if (node.type === "un" && node.op === "-" && node.arg.type === "num") return -node.arg.value;
  if (node.type === "vec") return node.items.map((n) => constantValue(c, n, what));
  c.error(node, `${what} must be a literal`);
}

// Compile a program against a room and a song. units is a list of
// { name, source } compiled in order, normally the library then the show.
// Returns the generated module source and the clip list.
export function compileProgram(units, { groups, centres, envs, events, timing }) {
  const c = new Compiler({ groups, centres, envs, events });
  const clips = [];
  const docs = [];
  let title;
  const program = units.flatMap((u) => parse(u));
  // Declare all top-level names first so order does not matter for functions.
  for (const stmt of program) {
    if (stmt.type !== "const") continue;
    c.unit = stmt.unit;
    if (c.taken(stmt.name, null, false))
      c.error(
        stmt,
        `'${stmt.name}' is already ${
          c.top.has(stmt.name)
            ? "defined (by the library or earlier)"
            : Object.hasOwn(CONTEXT, stmt.name)
              ? `a context name (${CONTEXT[stmt.name][2]})`
              : "a built-in"
        }; choose another name`,
      );
    if (stmt.init.type === "arrow") {
      c.top.set(stmt.name, { kind: "fn", name: stmt.name, node: stmt.init, unit: stmt.unit });
      if (stmt.doc) docs.push({ name: stmt.name, unit: stmt.unit.name, signature: signature(stmt), doc: stmt.doc });
    } else c.top.set(stmt.name, { kind: "pending", stmt });
  }
  for (const stmt of program) {
    c.unit = stmt.unit;
    if (stmt.type === "const") {
      if (stmt.init.type === "arrow") continue;
      c.top.delete(stmt.name);
      const r = c.expr(stmt.init, { vars: new Map(), parent: null, constOnly: stmt.name });
      if (isStr(r.type)) c.error(stmt, "top-level constants cannot be strings; write the string where it is used");
      const js = `t_${stmt.name}`;
      c.constants.push(`const ${js}=${r.js};`);
      c.top.set(stmt.name, { kind: "const", type: r.type, js });
      if (stmt.doc) docs.push({ name: stmt.name, unit: stmt.unit.name, signature: stmt.name, doc: stmt.doc });
      continue;
    }
    const e = stmt.expr;
    if (e.type !== "call" || e.callee.type !== "id" || !["title", "clip"].includes(e.callee.name))
      c.error(stmt, "top-level statements are const definitions, title(...) and clip(...)");
    if (e.callee.name === "title") {
      if (e.args.length !== 1 || e.args[0].type !== "str") c.error(e, 'title takes one string, like title("Afterimage")');
      title = e.args[0].value;
      continue;
    }
    clips.push(clip(c, e, timing, clips.length));
  }
  if (!clips.length) c.error({ pos: 0, unit: units.at(-1) }, "a show needs at least one clip(...)");
  const slots = [...c.slots].map(([name, s]) => ({ name, ...s }));
  const lets = [
    ...Object.keys(CONTEXT).map((k) => `c_${k}=0`),
    "c_j=0",
    "$envAt=null",
    ...slots.map((s) => `${s.name}=0`),
  ];
  const source = [
    `"use strict";`,
    `const {${RUNTIME_NAMES.join(",")}}=R;`,
    `const $G=GEO.membership,$X=GEO.x,$Y=GEO.y,$Z=GEO.z,$U=GEO.u,$I=GEO.i,$N=GEO.n,$F=GEO.f,$RX=GEO.rx,$RY=GEO.ry,$RZ=GEO.rz,$P=GEO.p;`,
    `let ${lets.join(",")},$prevBuf=null,$selfBuf=null;`,
    `const $memr=(k,j,o)=>MEM[k].read.read(j,o);`,
    `const $keep=(k,j,v)=>{const d=MEM[k].write.data,q=j*3;for(let a=0;a<3;a++){const x=v[a];d[q+a]=x>0?(x<1?x:1):0;}return v;};`,
    ...c.constants,
    ...c.emitted,
    ...clips.map((clip) => clip.js),
    `return {`,
    `setFrame(F){${frameAssignments(c.used, slots)}},`,
    `setClip(C){${clipAssignments(c.used, slots)}},`,
    `setPrev(b){$prevBuf=b},`,
    `clips:[${clips.map((cl) => cl.fn).join(",")}]};`,
  ].join("\n");
  return {
    title: title ?? "Untitled show",
    source,
    clips: clips.map(({ js, fn, ...rest }) => rest),
    slots,
    usesPrev: c.prev,
    usesSelf: c.selfUse,
    memories: c.memories,
    docs,
  };
}

function signature(stmt) {
  const params = stmt.init.params.map((p) => (p.default ? `${p.name} = ${sourceOf(stmt.unit, p.default)}` : p.name));
  return `${stmt.name}(${params.join(", ")})`;
}

function sourceOf(unit, node) {
  if (node.type === "num") return String(node.value);
  if (node.type === "str") return JSON.stringify(node.value);
  if (node.type === "un") return node.op + sourceOf(unit, node.arg);
  if (node.type === "id") return node.name;
  if (node.type === "vec") return `[${node.items.map((n) => sourceOf(unit, n)).join(", ")}]`;
  if (node.type === "call") return `${node.callee.name}(${node.args.map((n) => sourceOf(unit, n)).join(", ")})`;
  return "…";
}

function clip(c, e, timing, index) {
  const args = e.args;
  if (args.length < 3 || args.length > 4)
    c.error(e, "clip(from, to, effect, { on, blend, fade, gain, name }) takes three or four arguments");
  const from = timeValue(c, args[0], timing),
    to = timeValue(c, args[1], timing);
  if (!(Number.isFinite(from) && Number.isFinite(to)) || to <= from)
    c.error(e, `the clip must end after it starts (beats ${round(from)} to ${round(to)})`);
  if (to <= timing.first || from >= timing.last)
    c.error(e, `the clip (beats ${round(from)} to ${round(to)}) lies outside the song (beats ${round(timing.first)} to ${round(timing.last)})`);
  const options = { on: "room", blend: "screen", fade: [0, 0], gain: 1, name: `Clip ${index + 1}` };
  if (args[3]) {
    if (args[3].type !== "obj") c.error(args[3], "clip options are an object like { on: \"bars\", blend: \"add\" }");
    for (const prop of args[3].props) {
      if (!OPTIONS.includes(prop.key)) c.error(prop, `unknown clip option '${prop.key}'; choose ${OPTIONS.join(", ")}`);
      const value = constantValue(c, prop.value, `the ${prop.key} option`);
      options[prop.key] = value;
      const bad = (msg) => c.error(prop.value, msg);
      if (prop.key === "on") {
        const list = Array.isArray(value) ? value : [value];
        if (!list.length || list.some((g) => typeof g !== "string")) bad('on takes a group name or a list like ["bars", "counter"]');
        list.forEach((g) => c.lookupGroup(prop.value, g));
        options.on = list;
      }
      if (prop.key === "blend" && !BLENDS.includes(value)) bad(`blend is one of ${BLENDS.join(", ")}`);
      if (prop.key === "fade") {
        const pair = typeof value === "number" ? [value, value] : value;
        if (!Array.isArray(pair) || pair.length < 2 || pair.some((v) => typeof v !== "number" || v < 0))
          bad("fade is beats, or [in, out] beats");
        options.fade = pair.slice(0, 2);
      }
      if (prop.key === "gain" && !(typeof value === "number" && value >= 0 && value <= 4)) bad("gain is a number from 0 to 4");
      if (prop.key === "name" && typeof value !== "string") bad("name is a string");
    }
  }
  if (!Array.isArray(options.on)) options.on = [options.on];
  const effectNode = args[2];
  if (effectNode.type === "arrow") c.error(effectNode, "write the effect expression directly, without () =>");
  c.clipIndex = index;
  const r = c.expr(effectNode, { vars: new Map(), parent: null });
  if (r.type === NUM) c.error(effectNode, "a clip's effect must give a colour; multiply the number by a colour or gradient");
  if (r.type !== VEC) c.error(effectNode, `a clip's effect must give a colour, not ${typeName(r.type)}`);
  const fn = `clip${index}`;
  const blend = {
    screen: "$o[q]=1-(1-$o[q])*(1-v*$k);",
    add: "$o[q]+=v*$k;",
    max: "{const w=v*$k;if(w>$o[q])$o[q]=w;}",
    multiply: "$o[q]*=1-$k+v*$k;",
    replace: "$o[q]+=(v-$o[q])*$k;",
  }[options.blend];
  const js = `function ${fn}($idx,$o,$k,$sb,$sc){$selfBuf=$sb;for(let m=0;m<$idx.length;m++){const jj=$idx[m];c_j=jj;${pixelAssignments(c.used)}const col=${r.js};for(let q3=0;q3<3;q3++){let v=col[q3];v=v>0?(v<1?v:1):0;if($sc)$sc[jj*3+q3]=v;const q=jj*3+q3;${blend}}}}`;
  return { js, fn, name: options.name, from, to, on: options.on, blend: options.blend, fade: options.fade, gain: options.gain };
}

const round = (v) => Math.round(v * 100) / 100;

const PIXEL_SOURCES = { x: "$X", y: "$Y", z: "$Z", u: "$U", i: "$I", n: "$N", f: "$F", rx: "$RX", ry: "$RY", rz: "$RZ", p: "$P" };
function pixelAssignments(used) {
  return Object.entries(PIXEL_SOURCES)
    .filter(([k]) => used.has(k))
    .map(([k, src]) => `c_${k}=${src}[jj];`)
    .join("");
}
function frameAssignments(used, slots) {
  const frame = Object.entries(CONTEXT)
    .filter(([k, [, kind]]) => kind === "frame" && used.has(k))
    .map(([k]) => `c_${k}=F.${k};`);
  const values = slots
    .filter((s) => s.kind !== "count")
    .map((s) => `${s.name}=F.${s.kind}(${JSON.stringify(s.arg)});`);
  return ["$envAt=F.envAt;", ...frame, ...values].join("");
}
function clipAssignments(used, slots) {
  const clip = Object.entries(CONTEXT)
    .filter(([k, [, kind]]) => kind === "clip" && used.has(k))
    .map(([k]) => `c_${k}=C.${k};`);
  const counts = slots.filter((s) => s.kind === "count").map((s) => `${s.name}=C.count(${JSON.stringify(s.arg)});`);
  return [...clip, ...counts].join("");
}

// Reference for agents: context names, constants and builtins.
export function reference() {
  return {
    context: Object.fromEntries(Object.entries(CONTEXT).map(([k, [, kind, doc]]) => [k, `${doc} (${kind})`])),
    constants: Object.keys(CONSTANTS),
    functions: DOCS,
    clip: 'clip(from, to, effect, { on: "room" | group | [groups], blend: "screen" | "add" | "max" | "multiply" | "replace", fade: beats | [in, out], gain: 0..4, name: "..." }). Times are beat numbers or expressions of sec(s), start(i), end(i), drop(i), build(i) and END. Later clips draw over earlier ones.',
  };
}

// The runtime the generated module destructures from R.
const fract = (x) => x - Math.floor(x);
const mod = (a, b) => a - b * Math.floor(a / b);
const toLinear = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const toSrgb = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * Math.max(c, 0) ** (1 / 2.4) - 0.055);

function srgbToOklab([r, g, b]) {
  const [lr, lg, lb] = [r, g, b].map(toLinear);
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}
function oklabToSrgb([L, a, b]) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map((c) => Math.min(1, Math.max(0, toSrgb(c))));
}

const PERM = (() => {
  const p = Array.from({ length: 256 }, (_, i) => i);
  let seed = 1013904223;
  for (let i = 255; i > 0; i--) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    const j = seed % (i + 1);
    [p[i], p[j]] = [p[j], p[i]];
  }
  return Uint8Array.from([...p, ...p]);
})();
const GRADS = [
  [1, 1, 0], [-1, 1, 0], [1, -1, 0], [-1, -1, 0], [1, 0, 1], [-1, 0, 1],
  [1, 0, -1], [-1, 0, -1], [0, 1, 1], [0, -1, 1], [0, 1, -1], [0, -1, -1],
];
const fade5 = (t) => t * t * t * (t * (t * 6 - 15) + 10);
// Gradient components by permutation value, so a lookup never allocates.
const GX = Int8Array.from({ length: 256 }, (_, p) => GRADS[p % 12][0]),
  GY = Int8Array.from({ length: 256 }, (_, p) => GRADS[p % 12][1]),
  GZ = Int8Array.from({ length: 256 }, (_, p) => GRADS[p % 12][2]);
function corner(p, dx, dy, dz) {
  return GX[p] * dx + GY[p] * dy + GZ[p] * dz;
}
function noise3(x, y, z) {
  const X = Math.floor(x),
    Y = Math.floor(y),
    Z = Math.floor(z);
  x -= X;
  y -= Y;
  z -= Z;
  const xi = X & 255,
    yi = Y & 255,
    zi = Z & 255;
  const a = PERM[zi],
    b = PERM[zi + 1];
  const p000 = PERM[xi + PERM[yi + a]],
    p100 = PERM[xi + 1 + PERM[yi + a]],
    p010 = PERM[xi + PERM[yi + 1 + a]],
    p110 = PERM[xi + 1 + PERM[yi + 1 + a]],
    p001 = PERM[xi + PERM[yi + b]],
    p101 = PERM[xi + 1 + PERM[yi + b]],
    p011 = PERM[xi + PERM[yi + 1 + b]],
    p111 = PERM[xi + 1 + PERM[yi + 1 + b]];
  const u = fade5(x),
    v = fade5(y),
    w = fade5(z);
  const n000 = corner(p000, x, y, z),
    n100 = corner(p100, x - 1, y, z),
    n010 = corner(p010, x, y - 1, z),
    n110 = corner(p110, x - 1, y - 1, z),
    n001 = corner(p001, x, y, z - 1),
    n101 = corner(p101, x - 1, y, z - 1),
    n011 = corner(p011, x, y - 1, z - 1),
    n111 = corner(p111, x - 1, y - 1, z - 1);
  const x00 = n000 + (n100 - n000) * u,
    x10 = n010 + (n110 - n010) * u,
    x01 = n001 + (n101 - n001) * u,
    x11 = n011 + (n111 - n011) * u;
  const y0 = x00 + (x10 - x00) * v,
    y1 = x01 + (x11 - x01) * v;
  const value = y0 + (y1 - y0) * w;
  return Math.min(1, Math.max(0, 0.5 + 0.5 * value));
}

const RUNTIME = {
  $v: (n) => [n, n, n],
  $neg: (a) => [-a[0], -a[1], -a[2]],
  $addVV: (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]],
  $addVN: (a, b) => [a[0] + b, a[1] + b, a[2] + b],
  $addNV: (a, b) => [a + b[0], a + b[1], a + b[2]],
  $subVV: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
  $subVN: (a, b) => [a[0] - b, a[1] - b, a[2] - b],
  $subNV: (a, b) => [a - b[0], a - b[1], a - b[2]],
  $mulVV: (a, b) => [a[0] * b[0], a[1] * b[1], a[2] * b[2]],
  $mulVN: (a, b) => [a[0] * b, a[1] * b, a[2] * b],
  $mulNV: (a, b) => [a * b[0], a * b[1], a * b[2]],
  $divVV: (a, b) => [a[0] / b[0], a[1] / b[1], a[2] / b[2]],
  $divVN: (a, b) => [a[0] / b, a[1] / b, a[2] / b],
  $divNV: (a, b) => [a / b[0], a / b[1], a / b[2]],
  $vmod: (a, b) => cw(mod, a, b),
  $vpow: (a, b) => cw((x, y) => Math.max(x, 0) ** y, a, b),
  $cw1: (f, a) => [f(a[0]), f(a[1]), f(a[2])],
  $cw2: (f, a, b) => cw(f, a, b),
  $cw3: (f, a, b, c) => {
    const at = (v, i) => (typeof v === "number" ? v : v[i]);
    return [0, 1, 2].map((i) => f(at(a, i), at(b, i), at(c, i)));
  },
  $sqrt: (x) => Math.sqrt(Math.max(0, x)),
  $log: (x) => Math.log(Math.max(1e-9, x)),
  $asin: (x) => Math.asin(Math.max(-1, Math.min(1, x))),
  $acos: (x) => Math.acos(Math.max(-1, Math.min(1, x))),
  $fract: fract,
  $tri: (x) => 1 - Math.abs(1 - 2 * fract(x)),
  $sqr: (x) => (fract(x) < 0.5 ? 1 : 0),
  $wave: (x) => 0.5 + 0.5 * Math.cos(2 * Math.PI * x),
  $bell: (x) => Math.exp(-x * x),
  $sat: (x) => (x > 0 ? (x < 1 ? x : 1) : 0),
  $pow: (a, b) => Math.max(a, 0) ** b,
  $mod: mod,
  $step: (e, x) => (x >= e ? 1 : 0),
  $clamp: (x, lo, hi) => (x < lo ? lo : x > hi ? hi : x),
  $mix: (a, b, t) => a + (b - a) * t,
  $smoothstep: (e0, e1, x) => {
    const t = e1 === e0 ? (x >= e1 ? 1 : 0) : Math.min(1, Math.max(0, (x - e0) / (e1 - e0)));
    return t * t * (3 - 2 * t);
  },
  $dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  $len: (a) => Math.hypot(a[0], a[1], a[2]),
  $normalize: (a) => {
    const l = Math.hypot(a[0], a[1], a[2]) || 1;
    return [a[0] / l, a[1] / l, a[2] / l];
  },
  $cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  $dist: (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]),
  $luma: (c) => 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2],
  $hsv: (h, s, v) => {
    h = fract(h) * 6;
    s = Math.min(1, Math.max(0, s));
    const f = (k) => {
      const m = (k + h) % 6;
      return v * (1 - s * Math.max(0, Math.min(m, 4 - m, 1)));
    };
    return [f(5), f(3), f(1)];
  },
  $oklch: (l, c, h) => oklabToSrgb([l, c * Math.cos(2 * Math.PI * h), c * Math.sin(2 * Math.PI * h)]),
  $hue: (col, turns) => {
    const [L, a, b] = srgbToOklab(col);
    const angle = 2 * Math.PI * turns,
      cs = Math.cos(angle),
      sn = Math.sin(angle);
    return oklabToSrgb([L, a * cs - b * sn, a * sn + b * cs]);
  },
  $saturate: (col, amount) => {
    const [L, a, b] = srgbToOklab(col);
    return oklabToSrgb([L, a * amount, b * amount]);
  },
  // A gradient is a 1024-entry table mixed in OKLab; lookups never allocate.
  $gradient: (stops, cyclic) => {
    const lab = stops.map(srgbToOklab),
      n = lab.length,
      span = cyclic ? n : n - 1;
    const lut = Array.from({ length: 1024 }, (_, k) => {
      const pos = (k / (cyclic ? 1024 : 1023)) * span,
        i = Math.min(Math.floor(pos), span - 1),
        t = pos - i,
        a = lab[i],
        b = lab[(i + 1) % n];
      return oklabToSrgb([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]);
    });
    return { lut, cyclic };
  },
  $grad: (g, x) => {
    if (g.cyclic) return g.lut[Math.floor((x - Math.floor(x)) * 1024) & 1023];
    return g.lut[x > 0 ? (x < 1 ? Math.round(x * 1023) : 1023) : 0];
  },
  $noise: noise3,
  $noisev: (v) => noise3(v[0], v[1], v[2]),
  $fbm: (v, octaves) => {
    let sum = 0,
      amp = 0.5,
      norm = 0,
      f = 1;
    for (let o = 0; o < octaves; o++) {
      sum += amp * noise3(v[0] * f + o * 17.1, v[1] * f + o * 3.7, v[2] * f + o * 9.3);
      norm += amp;
      amp *= 0.5;
      f *= 2;
    }
    return sum / norm;
  },
  $hash: (a, b, c) => {
    let h = Math.imul(Math.round(a * 1000) | 0, 374761393) ^ Math.imul(Math.round(b * 1000) | 0, 668265263) ^ Math.imul(Math.round(c * 1000) | 0, 2246822519);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    h ^= h >>> 16;
    return (h >>> 0) / 4294967296;
  },
  $mem: (buf, j, k) => {
    if (!buf) return [0, 0, 0];
    return buf.read(j, k);
  },
  $sum: (n, f) => {
    let s = 0;
    for (let k = 0; k < n; k++) s += f(k);
    return s;
  },
  $sumV: (n, f) => {
    const s = [0, 0, 0];
    for (let k = 0; k < n; k++) {
      const v = f(k);
      s[0] += v[0];
      s[1] += v[1];
      s[2] += v[2];
    }
    return s;
  },
  $maxOf: (n, f) => {
    let s = -Infinity;
    for (let k = 0; k < n; k++) s = Math.max(s, f(k));
    return s;
  },
  $minOf: (n, f) => {
    let s = Infinity;
    for (let k = 0; k < n; k++) s = Math.min(s, f(k));
    return s;
  },
};
function cw(f, a, b) {
  const at = (v, i) => (typeof v === "number" ? v : v[i]);
  return [f(at(a, 0), at(b, 0)), f(at(a, 1), at(b, 1)), f(at(a, 2), at(b, 2))];
}
const RUNTIME_NAMES = Object.keys(RUNTIME);
export { RUNTIME };
