class me {
  /**
   * @type {T}
   */
  #t;
  #e = /* @__PURE__ */ new Set();
  /**
   * @param {T} current
   */
  constructor(t) {
    this.#t = t;
  }
  /**
   * @return {T}
   */
  get current() {
    return this.#t;
  }
  /**
   * @param {T} value
   */
  set current(t) {
    this.#t != t && (this.#t = t, this.#e.forEach((n) => n(t)));
  }
  /**
   * @type {import("hooks").Ref["on"]}
   */
  on(t) {
    return this.#e.add(t), () => this.#e.delete(t);
  }
}
const Bt = (e) => new me(e), at = Symbol.for("atomico.hooks");
globalThis[at] = globalThis[at] || {};
let A = globalThis[at];
const ye = Symbol.for("Atomico.suspense"), Wt = Symbol.for("Atomico.effect"), pe = Symbol.for("Atomico.layoutEffect"), qt = Symbol.for("Atomico.insertionEffect"), $ = (e, t, n) => {
  const { i: s, hooks: r } = A.c, o = r[s] = r[s] || {};
  return o.value = e(o.value), o.effect = t, o.tag = n, A.c.i++, r[s].value;
}, zt = (e) => $((t = Bt(e)) => t), H = () => $((e = Bt(A.c.host)) => e), Ht = () => A.c.update, ge = (e, t, n = 0) => {
  let s = {}, r = !1;
  const o = () => r, a = (d, i) => {
    for (const h in s) {
      const c = s[h];
      c.effect && c.tag === d && (c.value = c.effect(c.value, i));
    }
  };
  return { load: (d) => {
    A.c = { host: t, hooks: s, update: e, i: 0, id: n };
    let i;
    try {
      r = !1, i = d();
    } catch (h) {
      if (h !== ye) throw h;
      r = !0;
    } finally {
      A.c = null;
    }
    return i;
  }, cleanEffects: (d) => (a(qt, d), () => (a(pe, d), () => {
    a(Wt, d);
  })), isSuspense: o };
}, x = Symbol.for;
function Kt(e, t) {
  const n = e.length;
  if (n !== t.length) return !1;
  for (let s = 0; s < n; s++) {
    let r = e[s], o = t[s];
    if (r !== o) return !1;
  }
  return !0;
}
const k = (e) => typeof e == "function", Y = (e) => typeof e == "object", { isArray: be } = Array, ct = (e, t) => (t ? e instanceof HTMLStyleElement : !0) && "hydrate" in (e?.dataset || {});
function Jt(e, t) {
  let n;
  const s = (r) => {
    let { length: o } = r;
    for (let a = 0; a < o; a++) {
      const l = r[a];
      if (l && Array.isArray(l))
        s(l);
      else {
        const u = typeof l;
        if (l == null || u === "function" || u === "boolean")
          continue;
        u === "string" || u === "number" ? (n == null && (n = ""), n += l) : (n != null && (t(n), n = null), t(l));
      }
    }
  };
  s(e), n != null && t(n);
}
const Zt = (e, t, n) => (e.addEventListener(t, n), () => e.removeEventListener(t, n));
class Xt {
  /**
   *
   * @param {HTMLElement} target
   * @param {string} message
   * @param {string} value
   */
  constructor(t, n, s) {
    this.message = n, this.target = t, this.value = s;
  }
}
class Gt extends Xt {
}
class De extends Xt {
}
const W = "Custom", Ce = null, ve = { true: 1, "": 1, 1: 1 };
function we(e, t, n, s, r) {
  const {
    type: o,
    reflect: a,
    event: l,
    value: u,
    attr: d = Te(t)
  } = n?.name != W && Y(n) && n != Ce ? n : { type: n }, i = o?.name === W && o.map, h = u != null ? o == Function || !k(u) ? () => u : u : null;
  Object.defineProperty(e, t, {
    configurable: !0,
    /**
     * @this {import("dom").AtomicoThisInternal}
     * @param {any} newValue
     */
    set(c) {
      const m = this[t];
      h && o != Boolean && c == null && (c = h());
      const { error: y, value: b } = (i ? ke : Pe)(
        o,
        c
      );
      if (y && b != null)
        throw new Gt(
          this,
          `The value defined for prop '${t}' must be of type '${o.name}'`,
          b
        );
      m != b && (this._props[t] = b ?? void 0, this.update(), l && Qt(this, l), this.updated.then(() => {
        a && (this._ignoreAttr = d, Ee(this, o, d, this[t]), this._ignoreAttr = null);
      }));
    },
    /**
     * @this {import("dom").AtomicoThisInternal}
     */
    get() {
      return this._props[t];
    }
  }), h && (r[t] = h()), s[d] = { prop: t, type: o };
}
const Qt = (e, { type: t, base: n = CustomEvent, ...s }) => e.dispatchEvent(new n(t, s)), Te = (e) => e.replace(/([A-Z])/g, "-$1").toLowerCase(), Ee = (e, t, n, s) => s == null || t == Boolean && !s ? e.removeAttribute(n) : e.setAttribute(
  n,
  t?.name === W && t?.serialize ? t?.serialize(s) : Y(s) ? JSON.stringify(s) : t == Boolean ? "" : s
), Se = (e, t) => e == Boolean ? !!ve[t] : e == Number ? Number(t) : e == String ? t : e == Array || e == Object ? JSON.parse(t) : e.name == W ? t : (
  // TODO: If when defining reflect the prop can also be of type string?
  new e(t)
), ke = ({ map: e }, t) => {
  try {
    return { value: e(t), error: !1 };
  } catch {
    return { value: t, error: !0 };
  }
}, Pe = (e, t) => e == null || t == null ? { value: t, error: !1 } : e != String && t === "" ? { value: void 0, error: !1 } : e == Object || e == Array || e == Symbol ? {
  value: t,
  error: {}.toString.call(t) !== `[object ${e.name}]`
} : t instanceof e ? {
  value: t,
  error: e == Number && Number.isNaN(t.valueOf())
} : e == String || e == Number || e == Boolean ? {
  value: t,
  error: e == Number ? typeof t != "number" ? !0 : Number.isNaN(t) : e == String ? typeof t != "string" : typeof t != "boolean"
} : { value: t, error: !0 };
let Me = 0;
const Ne = (e) => {
  const t = (e?.dataset || {})?.hydrate || "";
  return t || "c" + Me++;
}, N = (e, t = HTMLElement) => {
  const n = {}, s = {}, r = "prototype" in t && t.prototype instanceof Element, o = r ? t : "base" in t ? t.base : HTMLElement, { props: a, styles: l } = r ? e : t;
  class u extends o {
    constructor() {
      super(), this._setup(), this._render = () => e({ ...this._props });
      for (const i in s) this[i] = s[i];
    }
    /**
     * @returns {import("core").Sheets[]}
     */
    static get styles() {
      return [super.styles, l];
    }
    async _setup() {
      if (this._props) return;
      this._props = {};
      let i, h;
      this.mounted = new Promise(
        (g) => this.mount = () => {
          g(), i != this.parentNode && (h != i ? this.unmounted.then(this.update) : this.update()), i = this.parentNode;
        }
      ), this.unmounted = new Promise(
        (g) => this.unmount = () => {
          g(), (i != this.parentNode || !this.isConnected) && (c.cleanEffects(!0)()(), h = this.parentNode, i = null);
        }
      ), this.symbolId = this.symbolId || Symbol(), this.symbolIdParent = Symbol();
      const c = ge(
        () => this.update(),
        this,
        Ne(this)
      );
      let m, y = !0;
      const b = ct(this);
      this.update = () => (m || (m = !0, this.updated = (this.updated || this.mounted).then(() => {
        try {
          const g = c.load(this._render), p = c.cleanEffects();
          return g && //@ts-ignore
          g.render(this, this.symbolId, b), m = !1, y && !c.isSuspense() && (y = !1, !b && Oe(this)), p();
        } finally {
          m = !1;
        }
      }).then(
        /**
         * @param {import("internal/hooks.js").CleanUseEffects} [cleanUseEffect]
         */
        (g) => {
          g && g();
        }
      )), this.updated), this.update();
    }
    connectedCallback() {
      this.mount(), super.connectedCallback && super.connectedCallback();
    }
    disconnectedCallback() {
      super.disconnectedCallback && super.disconnectedCallback(), this.unmount();
    }
    /**
     * @this {import("dom").AtomicoThisInternal}
     * @param {string} attr
     * @param {(string|null)} oldValue
     * @param {(string|null)} value
     */
    attributeChangedCallback(i, h, c) {
      if (n[i]) {
        if (i === this._ignoreAttr || h === c) return;
        const { prop: m, type: y } = n[i];
        try {
          this[m] = Se(y, c);
        } catch {
          throw new De(
            this,
            `The value defined as attr '${i}' cannot be parsed by type '${y.name}'`,
            c
          );
        }
      } else
        super.attributeChangedCallback(i, h, c);
    }
    static get props() {
      return { ...super.props, ...a };
    }
    static get observedAttributes() {
      const i = super.observedAttributes || [];
      for (const h in a)
        we(this.prototype, h, a[h], n, s);
      return Object.keys(n).concat(i);
    }
  }
  return u;
};
function Oe(e) {
  const { styles: t } = e.constructor, { shadowRoot: n } = e;
  if (n && t.length) {
    const s = [];
    Jt(t, (r) => {
      r && (r instanceof Element ? n.appendChild(r.cloneNode(!0)) : s.push(r));
    }), s.length && (n.adoptedStyleSheets = s);
  }
}
const Vt = (e) => (t, n) => {
  $(
    /**
     * Clean the effect hook
     * @type {import("internal/hooks.js").CollectorEffect}
     */
    ([s, r] = []) => ((r || !r) && (r && Kt(r, n) ? s = s || !0 : (k(s) && s(), s = null)), [s, n]),
    /**
     * @returns {any}
     */
    ([s, r], o) => o ? (k(s) && s(), []) : [s || t(), r],
    e
  );
}, q = Vt(Wt), Ue = Vt(qt);
class te extends Array {
  /**
   *
   * @param {any} initialState
   * @param {(nextState: any, state:any[], mount: boolean )=>void} mapState
   */
  constructor(t, n) {
    let s = !0;
    const r = (o) => {
      try {
        n(o, this, s);
      } finally {
        s = !1;
      }
    };
    super(void 0, r, n), r(t);
  }
  /**
   * The following code allows a mutable approach to useState
   * and useProp this with the idea of allowing an alternative
   * approach similar to Vue or Qwik of state management
   * @todo pending review with the community
   */
  // get value() {
  //     return this[0];
  // }
  // set value(nextState) {
  //     this[2](nextState, this);
  // }
}
const dt = (e) => {
  const t = Ht();
  return $(
    (n = new te(e, (s, r, o) => {
      s = k(s) ? s(r[0]) : s, s !== r[0] && (r[0] = s, o || t());
    })) => n
  );
}, T = (e, t) => {
  const [n] = $(([s, r, o = 0] = []) => ((!r || r && !Kt(r, t)) && (s = e()), [s, t, o]));
  return n;
}, ft = (e) => {
  const { current: t } = H();
  if (!(e in t))
    throw new Gt(
      t,
      `For useProp("${e}"), the prop does not exist on the host.`,
      e
    );
  return $(
    (n = new te(t[e], (s, r) => {
      s = k(s) ? s(t[e]) : s, t[e] = s;
    })) => (n[0] = t[e], n)
  );
}, E = (e, t = {}) => {
  const n = H();
  return n[e] || (n[e] = (s = t.detail) => Qt(n.current, {
    type: e,
    ...t,
    detail: s
  })), n[e];
}, it = x("atomico/options");
globalThis[it] = globalThis[it] || {
  sheet: !!document.adoptedStyleSheets
};
const K = globalThis[it], Ae = new Promise((e) => {
  K.ssr || (document.readyState === "loading" ? Zt(document, "DOMContentLoaded", e) : e());
}), $e = {
  checked: 1,
  value: 1,
  selected: 1
}, Fe = {
  list: 1,
  type: 1,
  size: 1,
  form: 1,
  width: 1,
  height: 1,
  src: 1,
  href: 1,
  slot: 1
}, Ye = {
  shadowDom: 1,
  staticNode: 1,
  cloneNode: 1,
  children: 1,
  key: 1
}, B = {}, lt = [];
class ut extends Text {
}
const Re = x("atomico/id"), R = x("atomico/type"), et = x("atomico/ref"), ee = x("atomico/vnode"), ne = () => {
};
function Ie(e, t, n) {
  return oe(this, e, t, n);
}
const se = (e, t, ...n) => {
  const s = t || B;
  let { children: r } = s;
  if (r = r ?? (n.length ? n : lt), e === ne)
    return r;
  const o = e ? e instanceof Node ? 1 : (
    //@ts-ignore
    e.prototype instanceof HTMLElement && 2
  ) : 0;
  if (o === !1 && e instanceof Function)
    return e(
      r != lt ? { children: r, ...s } : s
    );
  const a = K.render || Ie;
  return {
    [R]: ee,
    type: e,
    props: s,
    children: r,
    key: s.key,
    // key for lists by keys
    // define if the node declares its shadowDom
    shadow: s.shadowDom,
    // allows renderings to run only once
    static: s.staticNode,
    // defines whether the type is a childNode `1` or a constructor `2`
    raw: o,
    // defines whether to use the second parameter for document.createElement
    is: s.is,
    // clone the node if it comes from a reference
    clone: s.cloneNode,
    render: a
  };
};
function oe(e, t, n = Re, s, r) {
  let o;
  if (t && t[n] && t[n].vnode == e || e[R] != ee)
    return t;
  (e || !t) && (r = r || e.type == "svg", o = e.type != "host" && (e.raw == 1 ? (t && e.clone ? t[et] : t) != e.type : e.raw == 2 ? !(t instanceof e.type) : t ? t[et] || t.localName != e.type : !t), o && e.type != null && (e.raw == 1 && e.clone ? (s = !0, t = e.type.cloneNode(!0), t[et] = e.type) : t = e.raw == 1 ? e.type : e.raw == 2 ? new e.type() : r ? document.createElementNS(
    "http://www.w3.org/2000/svg",
    e.type
  ) : document.createElement(
    e.type,
    e.is ? { is: e.is } : void 0
  )));
  const a = t[n] ? t[n] : B, { vnode: l = B, cycle: u = 0 } = a;
  let { fragment: d, handlers: i } = a;
  const { children: h = lt, props: c = B } = l;
  if (i = o ? {} : i || {}, e.static && !o) return t;
  if (e.shadow && !t.shadowRoot && // @ts-ignore
  t.attachShadow({ mode: "open", ...e.shadow }), e.props != c && _e(t, c, e.props, i, r), e.children !== h) {
    const m = e.shadow ? t.shadowRoot : t;
    d = Le(
      e.children,
      /**
       * @todo for hydration use attribute and send childNodes
       */
      d,
      m,
      n,
      // add support to foreignObject, children will escape from svg
      !u && s,
      r && e.type == "foreignObject" ? !1 : r
    );
  }
  return t[n] = { vnode: e, handlers: i, fragment: d, cycle: u + 1 }, t;
}
function xe(e, t) {
  const n = new ut(""), s = new ut("");
  let r;
  if (e[t ? "prepend" : "append"](n), t) {
    let { lastElementChild: o } = e;
    for (; o; ) {
      const { previousElementSibling: a } = o;
      if (ct(o, !0) && !ct(a, !0)) {
        r = o;
        break;
      }
      o = a;
    }
  }
  return r ? r.before(s) : e.append(s), {
    markStart: n,
    markEnd: s
  };
}
function Le(e, t, n, s, r, o) {
  e = e == null ? null : be(e) ? e : [e];
  const a = t || xe(n, r), { markStart: l, markEnd: u, keyes: d } = a;
  let i;
  const h = d && /* @__PURE__ */ new Set();
  let c = l;
  if (e && Jt(e, (m) => {
    if (typeof m == "object" && !m[R])
      return;
    const y = m[R] && m.key, b = d && y != null && d.get(y);
    c != u && c === b ? h.delete(c) : c = c == u ? u : c.nextSibling;
    const g = d ? b : c;
    let p = g;
    if (m[R])
      p = oe(m, g, s, r, o);
    else {
      const P = m + "";
      !(p instanceof Text) || p instanceof ut ? p = new Text(P) : p.data != P && (p.data = P);
    }
    p != c && (d && h.delete(p), !g || d ? (n.insertBefore(p, c), d && c != u && h.add(c)) : g == u ? n.insertBefore(p, u) : (n.replaceChild(p, g), c = p)), y != null && (i = i || /* @__PURE__ */ new Map(), i.set(y, p));
  }), c = c == u ? u : c.nextSibling, t && c != u)
    for (; c != u; ) {
      const m = c;
      c = c.nextSibling, m.remove();
    }
  return h && h.forEach((m) => m.remove()), a.keyes = i, a;
}
function _e(e, t, n, s, r) {
  for (const o in t)
    !(o in n) && Ut(e, o, t[o], null, r, s);
  for (const o in n)
    Ut(e, o, t[o], n[o], r, s);
}
function Ut(e, t, n, s, r, o) {
  if (t = t == "class" && !r ? "className" : t, n = n ?? null, s = s ?? null, t in e && $e[t] && (n = e[t]), !(s === n || Ye[t] || t[0] == "_"))
    if (e.localName === "slot" && t === "assignNode" && "assign" in e)
      e.assign(s);
    else if (t[0] == "o" && t[1] == "n" && (k(s) || k(n)))
      je(e, t.slice(2), s, o);
    else if (t == "ref")
      s && (k(s) ? s(e) : s.current = e);
    else if (t == "style") {
      const { style: a } = e;
      n = n || "", s = s || "";
      const l = Y(n), u = Y(s);
      if (l)
        for (const d in n)
          if (u)
            !(d in s) && At(a, d, null);
          else
            break;
      if (u)
        for (const d in s) {
          const i = s[d];
          l && n[d] === i || At(a, d, i);
        }
      else
        a.cssText = s;
    } else {
      const a = t[0] == "$" ? t.slice(1) : t;
      a === t && (!r && !Fe[t] && t in e || k(s) || k(n)) ? e[t] = s ?? "" : s == null ? e.removeAttribute(a) : e.setAttribute(
        a,
        Y(s) ? JSON.stringify(s) : s
      );
    }
}
function je(e, t, n, s) {
  if (s.handleEvent || (s.handleEvent = (r) => s[r.type].call(e, r)), n) {
    if (!s[t]) {
      const r = n.capture || n.once || n.passive ? Object.assign({}, n) : null;
      e.addEventListener(t, s, r);
    }
    s[t] = n;
  } else
    s[t] && (e.removeEventListener(t, s), delete s[t]);
}
function At(e, t, n) {
  let s = "setProperty";
  n == null && (s = "removeProperty", n = null), ~t.indexOf("-") ? e[s](t, n) : e[t] = n;
}
const Be = se("host", { style: "display: contents" }), re = "value", ht = (e, t) => {
  const n = H(), s = zt();
  Ue(
    () => Zt(
      n.current,
      "ConnectContext",
      /**
       * @param {CustomEvent<import("context").DetailConnectContext>} event
       */
      (r) => {
        r.composedPath().at(0) !== r.currentTarget && e === r.detail.id && (r.stopPropagation(), r.detail.connect(s));
      }
    ),
    [e]
  ), s.current = t;
}, J = (e) => {
  const t = E("ConnectContext", {
    bubbles: !0,
    composed: !0
  }), [n, s] = dt(() => {
    if (K.ssr) return;
    let o;
    return t({
      id: e,
      /**
       * @param {import("core").Ref} parentContext
       */
      connect(a) {
        o = a;
      }
    }), o;
  }), r = Ht();
  return q(() => {
    Ae.then(
      () => t({
        id: e,
        connect: s
      })
    );
  }, [e]), q(() => {
    if (n)
      return n.on(r);
  }, [n]), n?.current || e[re];
}, mt = (e) => {
  const t = N(
    ({ value: n }) => (ht(t, n), Be),
    {
      props: {
        value: {
          type: Object,
          value: () => e
        }
      }
    }
  );
  return t[re] = e, t;
};
mt({
  /**
   *
   * @param {string} type
   * @param {string} id
   */
  dispatch(e, t) {
  }
});
const $t = {};
function Z(e, ...t) {
  const n = (e.raw || e).reduce(
    (s, r, o) => s + r + (t[o] || ""),
    ""
  );
  return $t[n] = $t[n] || We(n);
}
function We(e) {
  if (K.sheet) {
    const t = new CSSStyleSheet();
    return t.replaceSync(e), t;
  } else {
    const t = document.createElement("style");
    return t.textContent = e, t;
  }
}
const f = (e, t, n) => (t == null ? t = { key: n } : t.key = n, se(e, t)), S = f, yt = Z`*,*:before,*:after{box-sizing:border-box}button{padding:0;touch-action:manipulation;cursor:pointer;user-select:none}`, pt = Z`.vh{position:absolute;transform:scale(0)}`;
let Ft = !1;
function qe(e) {
  return e === 0 && !Ft && (Ft = !0, console.warn(
    "[cally] Using 0 for Sunday in firstDayOfWeek is deprecated and will be removed in v1. Use 7 instead."
  )), e === 7 ? 0 : e;
}
function gt() {
  const e = /* @__PURE__ */ new Date();
  return new C(e.getFullYear(), e.getMonth() + 1, e.getDate());
}
const ze = 864e5;
function He(e) {
  const t = w(e);
  t.setUTCDate(t.getUTCDate() + 3 - (t.getUTCDay() + 6) % 7);
  const n = new Date(Date.UTC(t.getUTCFullYear(), 0, 4));
  return 1 + Math.round(
    ((t.getTime() - n.getTime()) / ze - 3 + (n.getUTCDay() + 6) % 7) / 7
  );
}
function bt(e, t = 0) {
  const n = w(e), s = n.getUTCDay(), r = (s < t ? 7 : 0) + s - t;
  return n.setUTCDate(n.getUTCDate() - r), C.from(n);
}
function ae(e, t = 0) {
  return bt(e, t).add({ days: 6 });
}
function Dt(e) {
  return C.from(new Date(Date.UTC(e.year, e.month, 0)));
}
function X(e, t, n) {
  return t && C.compare(e, t) < 0 ? t : n && C.compare(e, n) > 0 ? n : e;
}
const Ke = { days: 1 };
function Je(e, t = 0) {
  let n = bt(e.toPlainDate(), t);
  const s = ae(Dt(e), t), r = [];
  for (; C.compare(n, s) < 0; ) {
    const o = [];
    for (let a = 0; a < 7; a++)
      o.push(n), n = n.add(Ke);
    r.push(o);
  }
  return r;
}
function w(e) {
  return new Date(Date.UTC(e.year, e.month - 1, e.day ?? 1));
}
const Ze = /^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[0-1])$/, nt = (e, t) => e.toString().padStart(t, "0");
class C {
  constructor(t, n, s) {
    this.year = t, this.month = n, this.day = s;
  }
  // this is an incomplete implementation that only handles arithmetic on a single unit at a time.
  // i didn't want to get into more complex arithmetic since it get tricky fast
  // this is enough to serve my needs and will still be a drop-in replacement when actual Temporal API lands
  add(t) {
    const n = w(this);
    if ("days" in t)
      return n.setUTCDate(this.day + t.days), C.from(n);
    let { year: s, month: r } = this;
    "months" in t ? (r = this.month + t.months, n.setUTCMonth(r - 1)) : (s = this.year + t.years, n.setUTCFullYear(s));
    const o = C.from(w({ year: s, month: r, day: 1 }));
    return X(C.from(n), o, Dt(o));
  }
  toString() {
    return `${nt(this.year, 4)}-${nt(this.month, 2)}-${nt(this.day, 2)}`;
  }
  toPlainYearMonth() {
    return new O(this.year, this.month);
  }
  equals(t) {
    return C.compare(this, t) === 0;
  }
  static compare(t, n) {
    return t.year < n.year ? -1 : t.year > n.year ? 1 : t.month < n.month ? -1 : t.month > n.month ? 1 : t.day < n.day ? -1 : t.day > n.day ? 1 : 0;
  }
  static from(t) {
    if (typeof t == "string") {
      const n = t.match(Ze);
      if (!n)
        throw new TypeError(t);
      const [, s, r, o] = n;
      return new C(
        parseInt(s, 10),
        parseInt(r, 10),
        parseInt(o, 10)
      );
    }
    return new C(
      t.getUTCFullYear(),
      t.getUTCMonth() + 1,
      t.getUTCDate()
    );
  }
}
class O {
  constructor(t, n) {
    this.year = t, this.month = n;
  }
  add(t) {
    const n = w(this), s = (t.months ?? 0) + (t.years ?? 0) * 12;
    return n.setUTCMonth(n.getUTCMonth() + s), new O(n.getUTCFullYear(), n.getUTCMonth() + 1);
  }
  equals(t) {
    return this.year === t.year && this.month === t.month;
  }
  toPlainDate() {
    return new C(this.year, this.month, 1);
  }
  static compare(t, n) {
    return t.year < n.year ? -1 : t.year > n.year ? 1 : t.month < n.month ? -1 : t.month > n.month ? 1 : 0;
  }
}
const Yt = /* @__PURE__ */ new Date(), G = mt({
  type: "date",
  value: new O(Yt.getUTCFullYear(), Yt.getUTCMonth() + 1)
});
customElements.define("calendar-heading-ctx", G);
function z(e, t) {
  if (t)
    try {
      return e.from(t);
    } catch {
    }
}
function M(e) {
  const [t, n] = ft(e);
  return [T(() => z(C, t), [t]), (o) => n(o?.toString())];
}
function Xe(e) {
  const [t = "", n] = ft(e);
  return [T(() => {
    const [o, a] = t.split("/"), l = z(C, o), u = z(C, a);
    return l && u ? [l, u] : [];
  }, [t]), (o) => n(`${o[0]}/${o[1]}`)];
}
function Ge(e) {
  const [t = "", n] = ft(e);
  return [T(() => {
    const o = [];
    for (const a of t.trim().split(/\s+/)) {
      const l = z(C, a);
      l && o.push(l);
    }
    return o;
  }, [t]), (o) => n(o.join(" "))];
}
function Q(e, t) {
  return T(
    () => new Intl.DateTimeFormat(t, { timeZone: "UTC", ...e }),
    [t, e]
  );
}
function Rt(e, t, n) {
  const s = Q(e, n);
  return T(() => {
    const r = [], o = /* @__PURE__ */ new Date();
    for (var a = 0; a < 7; a++) {
      const l = (o.getUTCDay() - t + 7) % 7;
      r[l] = s.format(o), o.setUTCDate(o.getUTCDate() + 1);
    }
    return r;
  }, [t, s]);
}
const It = (e, t, n) => X(e, t, n) === e, xt = (e) => e.target.matches(":dir(ltr)"), Qe = { month: "long", day: "numeric" }, Ve = { weekday: "long" }, st = { bubbles: !0 };
function tn({ props: e, context: t }) {
  const { offset: n } = e, {
    firstDayOfWeek: s,
    isDateDisallowed: r,
    min: o,
    max: a,
    today: l,
    page: u,
    locale: d,
    focusedDate: i,
    formatWeekday: h
  } = t, c = l ?? gt(), m = Rt(Ve, s, d), y = T(
    () => ({ weekday: h }),
    [h]
  ), b = Rt(y, s, d), g = Q(Qe, d), p = T(
    () => u.start.add({ months: n }),
    [u, n]
  );
  ht(G, { type: "date", value: p, locale: d });
  const P = T(
    () => Je(p, s),
    [p, s]
  ), V = E("focusday", st), le = E("selectday", st), ue = E("hoverday", st);
  function Et(D) {
    V(X(D, o, a));
  }
  function de(D) {
    let v;
    switch (D.key) {
      case "ArrowRight":
        v = i.add({ days: xt(D) ? 1 : -1 });
        break;
      case "ArrowLeft":
        v = i.add({ days: xt(D) ? -1 : 1 });
        break;
      case "ArrowDown":
        v = i.add({ days: 7 });
        break;
      case "ArrowUp":
        v = i.add({ days: -7 });
        break;
      case "PageUp":
        v = i.add(D.shiftKey ? { years: -1 } : { months: -1 });
        break;
      case "PageDown":
        v = i.add(D.shiftKey ? { years: 1 } : { months: 1 });
        break;
      case "Home":
        v = bt(i, s);
        break;
      case "End":
        v = ae(i, s);
        break;
      default:
        return;
    }
    Et(v), D.preventDefault();
  }
  function fe(D) {
    const v = p.equals(D);
    if (!t.showOutsideDays && !v)
      return;
    const he = D.equals(i), St = D.equals(c), _ = w(D), j = r?.(_), kt = !It(D, o, a);
    let Pt = "", U;
    if (t.type === "range") {
      const [F, tt] = t.value, Nt = F?.equals(D), Ot = tt?.equals(D);
      U = F && tt && It(D, F, tt), Pt = `${Nt ? "range-start" : ""} ${Ot ? "range-end" : ""} ${U && !Nt && !Ot ? "range-inner" : ""}`;
    } else t.type === "multi" ? U = t.value.some((F) => F.equals(D)) : U = t.value?.equals(D);
    const Mt = _.getUTCDay();
    return {
      part: `${`button day day-${Mt === 0 ? "0 day-7" : Mt} ${// we don't want outside days to ever be shown as selected
      v ? U ? "selected" : "" : "outside"} ${j ? "disallowed" : ""} ${St ? "today" : ""} ${t.getDayParts?.(_) ?? ""}`} ${Pt}`,
      tabindex: v && he ? 0 : -1,
      disabled: kt,
      "aria-disabled": j ? "true" : void 0,
      "aria-pressed": v && U,
      "aria-current": St ? "date" : void 0,
      "aria-label": g.format(_),
      onkeydown: de,
      onclick() {
        j || le(D), Et(D);
      },
      onmouseover() {
        !j && !kt && ue(D);
      }
    };
  }
  return {
    weeks: P,
    yearMonth: p,
    daysLong: m,
    daysVisible: b,
    getDayProps: fe
  };
}
const ot = gt(), L = mt({
  type: "date",
  firstDayOfWeek: 1,
  focusedDate: ot,
  page: { start: ot.toPlainYearMonth(), end: ot.toPlainYearMonth() }
});
customElements.define("calendar-ctx", L);
const I = N(
  (e) => {
    const t = J(G), n = T(() => {
      const o = {};
      return e.year && (o.year = e.year), e.month && (o.month = e.month), o;
    }, [e.year, e.month]), s = Q(n, t.locale), r = t.type === "range" ? s.formatRange(w(t.value.start), w(t.value.end)) : s.format(w(t.value));
    return /* @__PURE__ */ f("host", { shadowDom: !0, children: r });
  },
  {
    props: {
      year: {
        type: String,
        value: () => {
        }
      },
      month: {
        type: String,
        value: () => {
        }
      }
    }
  }
);
customElements.define("calendar-heading", I);
const en = (e, t) => (t + e) % 7, nn = N(
  (e) => {
    const t = J(L), n = zt(), s = tn({ props: e, context: t });
    function r() {
      n.current.querySelector("button[tabindex='0']")?.focus();
    }
    return /* @__PURE__ */ S("host", { shadowDom: !0, focus: r, children: [
      /* @__PURE__ */ f(I, { month: "long", id: "h", class: "vh" }),
      /* @__PURE__ */ f("slot", { name: "heading", part: "heading", children: /* @__PURE__ */ f(I, { month: "long", "aria-hidden": "true" }) }),
      /* @__PURE__ */ S("table", { ref: n, "aria-labelledby": "h", part: "table", children: [
        /* @__PURE__ */ S("colgroup", { children: [
          t.showWeekNumbers && /* @__PURE__ */ f("col", { part: "col-weeknumber" }),
          /* @__PURE__ */ f("col", { part: "col-1" }),
          /* @__PURE__ */ f("col", { part: "col-2" }),
          /* @__PURE__ */ f("col", { part: "col-3" }),
          /* @__PURE__ */ f("col", { part: "col-4" }),
          /* @__PURE__ */ f("col", { part: "col-5" }),
          /* @__PURE__ */ f("col", { part: "col-6" }),
          /* @__PURE__ */ f("col", { part: "col-7" })
        ] }),
        /* @__PURE__ */ f("thead", { children: /* @__PURE__ */ S("tr", { part: "tr head", children: [
          t.showWeekNumbers && /* @__PURE__ */ f("th", { part: "th weeknumber", children: /* @__PURE__ */ S("slot", { name: "weeknumber", children: [
            /* @__PURE__ */ f("span", { class: "vh", children: "Week" }),
            /* @__PURE__ */ f("span", { "aria-hidden": "true", children: "#" })
          ] }) }),
          s.daysLong.map((o, a) => {
            const l = en(t.firstDayOfWeek, a);
            return /* @__PURE__ */ S(
              "th",
              {
                part: `th day day-${l === 0 ? "0 day-7" : l}`,
                scope: "col",
                children: [
                  /* @__PURE__ */ f("span", { class: "vh", children: o }),
                  /* @__PURE__ */ f("span", { "aria-hidden": "true", children: s.daysVisible[a] })
                ]
              }
            );
          })
        ] }) }),
        /* @__PURE__ */ f("tbody", { children: s.weeks.map((o, a) => /* @__PURE__ */ S("tr", { part: "tr week", children: [
          t.showWeekNumbers && /* @__PURE__ */ f("th", { class: "num", part: "th weeknumber", scope: "row", children: He(o[0]) }),
          o.map((l, u) => {
            const d = s.getDayProps(l);
            return /* @__PURE__ */ f("td", { part: "td", children: d && /* @__PURE__ */ f("button", { class: "num", ...d, children: l.day }) }, u);
          })
        ] }, a)) })
      ] })
    ] });
  },
  {
    props: {
      offset: {
        type: Number,
        value: 0
      }
    },
    styles: [
      yt,
      pt,
      Z`:host{--color-accent: black;--color-text-on-accent: white;display:flex;flex-direction:column;gap:.25rem;text-align:center;inline-size:fit-content}table{border-collapse:collapse;font-size:.875rem}th{inline-size:2.25rem;block-size:2.25rem}td{padding-inline:0}.num{font-variant-numeric:tabular-nums}button{color:inherit;font-size:inherit;background:transparent;border:0;block-size:2.25rem;inline-size:2.25rem}button:hover:where(:not(:disabled,[aria-disabled])){background:#0000000d}button:is([aria-pressed=true],:focus-visible){background:var(--color-accent);color:var(--color-text-on-accent)}button:focus-visible{outline:1px solid var(--color-text-on-accent);outline-offset:-2px}button:disabled,:host::part(outside),:host::part(disallowed){cursor:default;opacity:.5}`
    ]
  }
);
customElements.define("calendar-month", nn);
function Lt(e) {
  return /* @__PURE__ */ f(
    "button",
    {
      part: `button ${e.name} ${e.onclick ? "" : "disabled"}`,
      onclick: e.onclick,
      "aria-disabled": e.onclick ? null : "true",
      children: /* @__PURE__ */ f("slot", { name: e.name, children: e.children })
    }
  );
}
function Ct(e) {
  return /* @__PURE__ */ f(
    L,
    {
      value: {
        ...e,
        firstDayOfWeek: qe(e.firstDayOfWeek)
      },
      onselectday: e.onSelect,
      onfocusday: e.onFocus,
      onhoverday: e.onHover,
      children: /* @__PURE__ */ S("div", { role: "group", "aria-labelledby": "h", part: "container", children: [
        /* @__PURE__ */ f(
          I,
          {
            month: "long",
            year: "numeric",
            id: "h",
            class: "vh",
            "aria-live": "polite",
            "aria-atomic": "true"
          }
        ),
        /* @__PURE__ */ S("div", { part: "header", children: [
          /* @__PURE__ */ f(Lt, { name: "previous", onclick: e.previous, children: "Previous" }),
          /* @__PURE__ */ f("slot", { part: "heading", name: "heading", children: /* @__PURE__ */ f(I, { year: "numeric", "aria-hidden": "true" }) }),
          /* @__PURE__ */ f(Lt, { name: "next", onclick: e.next, children: "Next" })
        ] }),
        /* @__PURE__ */ f("slot", { part: "months" })
      ] })
    }
  );
}
const vt = {
  value: {
    type: String,
    value: ""
  },
  min: {
    type: String,
    value: ""
  },
  max: {
    type: String,
    value: ""
  },
  today: {
    type: String,
    value: ""
  },
  isDateDisallowed: {
    type: Function,
    value: (e) => !1
  },
  formatWeekday: {
    type: String,
    value: () => "narrow"
  },
  getDayParts: {
    type: Function,
    value: (e) => ""
  },
  firstDayOfWeek: {
    type: Number,
    value: () => 1
  },
  showOutsideDays: {
    type: Boolean,
    value: !1
  },
  locale: {
    type: String,
    value: () => {
    }
  },
  months: {
    type: Number,
    value: 1
  },
  focusedDate: {
    type: String,
    value: () => {
    }
  },
  pageBy: {
    type: String,
    value: () => "months"
  },
  showWeekNumbers: {
    type: Boolean,
    value: !1
  }
}, wt = [
  yt,
  pt,
  Z`:host{display:block;inline-size:fit-content}:host::part(container){display:flex;flex-direction:column;gap:1em}:host::part(header){display:flex;align-items:center;justify-content:space-between}:host::part(heading){font-weight:700;font-size:1.25em}:host::part(button){display:flex;align-items:center;justify-content:center}:host::part(button disabled){cursor:default;opacity:.5}`
];
function rt(e, t) {
  return (t.year - e.year) * 12 + t.month - e.month;
}
const _t = (e, t, n = "months") => (t === 12 && n !== "single" && (e = new O(e.year, 1)), {
  start: e,
  end: e.add({ months: t - 1 })
});
function sn({
  pageBy: e,
  focusedDate: t,
  months: n,
  max: s,
  min: r,
  goto: o
}) {
  const a = e === "single" ? 1 : n, [l, u] = dt(
    () => _t(t.toPlainYearMonth(), n, e)
  ), d = E("pagechange"), i = (c, m = l.start) => {
    const y = rt(m, c.toPlainYearMonth());
    return y >= 0 && y < n;
  }, h = (c, m = !1) => {
    const y = _t(l.start.add({ months: c }), n, e);
    if (u(y), m && !i(t, y.start)) {
      const b = rt(t.toPlainYearMonth(), y.start);
      o(t.add({ months: b }));
    }
    d({
      start: w(y.start),
      end: w(Dt(y.end))
    });
  };
  return q(() => {
    if (i(t))
      return;
    const c = rt(l.start, t.toPlainYearMonth());
    h(c === -1 ? -a : c === n ? a : Math.floor(c / n) * n);
  }, [t, a, n]), {
    page: l,
    previous: !r || !i(r) ? () => h(-a, !0) : void 0,
    next: !s || !i(s) ? () => h(a, !0) : void 0
  };
}
function Tt({
  months: e,
  pageBy: t,
  locale: n,
  focusedDate: s,
  setFocusedDate: r
}) {
  const [o] = M("min"), [a] = M("max"), [l] = M("today"), u = E("focusday"), d = E("change", { bubbles: !0 }), i = T(
    () => X(s ?? l ?? gt(), o, a),
    [s, l, o, a]
  );
  function h(p) {
    r(p), u(w(p));
  }
  const { next: c, previous: m, page: y } = sn({
    pageBy: t,
    focusedDate: i,
    months: e,
    min: o,
    max: a,
    goto: h
  });
  ht(G, { type: "range", value: y, locale: n });
  const b = H();
  function g(p) {
    const P = p?.target ?? "day";
    P === "day" ? b.current.querySelectorAll("calendar-month").forEach((V) => V.focus(p)) : b.current.shadowRoot.querySelector(`[part~='${P}']`).focus(p);
  }
  return {
    page: y,
    focusedDate: i,
    dispatch: d,
    onFocus(p) {
      p.stopPropagation(), h(p.detail), setTimeout(g);
    },
    min: o,
    max: a,
    today: l,
    next: c,
    previous: m,
    focus: g
  };
}
const on = N(
  (e) => {
    const [t, n] = M("value"), [s = t, r] = M("focusedDate"), o = Tt({
      ...e,
      focusedDate: s,
      setFocusedDate: r
    });
    function a(l) {
      n(l.detail), o.dispatch();
    }
    return /* @__PURE__ */ f("host", { shadowDom: !0, focus: o.focus, children: /* @__PURE__ */ f(
      Ct,
      {
        ...e,
        ...o,
        type: "date",
        value: t,
        onSelect: a
      }
    ) });
  },
  { props: vt, styles: wt }
);
customElements.define("calendar-date", on);
function ce(e) {
  return /* @__PURE__ */ S(ne, { children: [
    /* @__PURE__ */ f("label", { part: "label", for: "s", children: /* @__PURE__ */ f("slot", { name: "label", children: e.label }) }),
    /* @__PURE__ */ f("select", { id: "s", part: "select", onchange: e.onChange, children: e.options.map((t) => /* @__PURE__ */ f("option", { part: "option", ...t })) })
  ] });
}
const ie = [yt, pt];
function rn(e, t) {
  return Array.from({ length: e }, (n, s) => t(s));
}
function an(e) {
  const { min: t, max: n, focusedDate: s } = J(L), r = E("focusday", { bubbles: !0 }), o = s.toPlainYearMonth(), a = o.year, l = Math.floor(e.maxYears / 2), u = a - l, d = a + (e.maxYears - l - 1), i = Math.max(u, t?.year ?? -1 / 0), h = Math.min(d, n?.year ?? 1 / 0), c = rn(h - i + 1, (y) => {
    const b = i + y;
    return {
      label: `${b}`,
      value: `${b}`,
      selected: b === o.year
    };
  });
  function m(y) {
    const g = parseInt(y.currentTarget.value) - o.year;
    r(s.add({ years: g }));
  }
  return { options: c, onChange: m };
}
const cn = N(
  (e) => {
    const t = an(e);
    return /* @__PURE__ */ f("host", { shadowDom: !0, children: /* @__PURE__ */ f(ce, { label: "Year", ...t }) });
  },
  {
    props: {
      maxYears: { type: Number, value: 20 }
    },
    styles: ie
  }
);
customElements.define("calendar-select-year", cn);
function ln(e) {
  const { min: t, max: n, focusedDate: s, locale: r } = J(L), o = E("focusday", { bubbles: !0 }), a = T(
    () => ({ month: e.formatMonth }),
    [e.formatMonth]
  ), l = Q(a, r), u = T(() => {
    const c = [], m = /* @__PURE__ */ new Date();
    m.setUTCDate(1);
    for (var y = 0; y < 12; y++) {
      const b = (m.getUTCMonth() + 12) % 12;
      c[b] = l.format(m), m.setUTCMonth(m.getUTCMonth() + 1);
    }
    return c;
  }, [l]), d = s.toPlainYearMonth(), i = u.map((c, m) => {
    const y = m + 1, b = d.add({ months: y - d.month }), g = t != null && O.compare(b, t) < 0 || n != null && O.compare(b, n) > 0;
    return {
      label: c,
      value: `${y}`,
      disabled: g,
      selected: y === d.month
    };
  });
  function h(c) {
    const y = parseInt(c.currentTarget.value) - d.month;
    o(s.add({ months: y }));
  }
  return { options: i, onChange: h };
}
const un = N(
  (e) => {
    const t = ln(e);
    return /* @__PURE__ */ f("host", { shadowDom: !0, children: /* @__PURE__ */ f(ce, { label: "Month", ...t }) });
  },
  {
    props: {
      formatMonth: {
        type: String,
        value: () => "long"
      }
    },
    styles: ie
  }
);
customElements.define("calendar-select-month", un);
const jt = (e, t) => C.compare(e, t) < 0 ? [e, t] : [t, e], dn = N(
  (e) => {
    const [t, n] = Xe("value"), [s = t[0], r] = M("focusedDate"), o = Tt({
      ...e,
      focusedDate: s,
      setFocusedDate: r
    }), a = E("rangestart"), l = E("rangeend"), [u, d] = M(
      "tentative"
    ), [i, h] = dt();
    q(() => h(void 0), [u]);
    function c(g) {
      o.onFocus(g), m(g);
    }
    function m(g) {
      g.stopPropagation(), u && h(g.detail);
    }
    function y(g) {
      const p = g.detail;
      g.stopPropagation(), u ? (n(jt(u, p)), d(void 0), l(w(p)), o.dispatch()) : (d(p), a(w(p)));
    }
    const b = u ? jt(u, i ?? u) : t;
    return /* @__PURE__ */ f("host", { shadowDom: !0, focus: o.focus, children: /* @__PURE__ */ f(
      Ct,
      {
        ...e,
        ...o,
        type: "range",
        value: b,
        onFocus: c,
        onHover: m,
        onSelect: y
      }
    ) });
  },
  {
    props: {
      ...vt,
      tentative: {
        type: String,
        value: ""
      }
    },
    styles: wt
  }
);
customElements.define("calendar-range", dn);
const fn = N(
  (e) => {
    const [t, n] = Ge("value"), [s = t[0], r] = M("focusedDate"), o = Tt({
      ...e,
      focusedDate: s,
      setFocusedDate: r
    });
    function a(l) {
      const u = [...t], d = t.findIndex((i) => i.equals(l.detail));
      d < 0 ? u.push(l.detail) : u.splice(d, 1), n(u), o.dispatch();
    }
    return /* @__PURE__ */ f("host", { shadowDom: !0, focus: o.focus, children: /* @__PURE__ */ f(
      Ct,
      {
        ...e,
        ...o,
        type: "multi",
        value: t,
        onSelect: a
      }
    ) });
  },
  { props: vt, styles: wt }
);
customElements.define("calendar-multi", fn);
export {
  on as CalendarDate,
  I as CalendarHeading,
  nn as CalendarMonth,
  fn as CalendarMulti,
  dn as CalendarRange,
  un as CalendarSelectMonth,
  cn as CalendarSelectYear
};
