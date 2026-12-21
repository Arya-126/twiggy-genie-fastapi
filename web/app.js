const el = (id) => document.getElementById(id);
let profile,
  mode = "demo",
  feed,
  active = false,
  latestCart;
const inviteCode = new URLSearchParams(location.hash.slice(1)).get("invite");
const textNode = (tag, text, cls) => {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
function notice(text) {
  el("notice").textContent = text;
  setTimeout(() => {
    if (el("notice").textContent === text) el("notice").textContent = "";
  }, 5000);
}
async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json();
  if (!r.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail),
    );
  return data;
}
function setMode(m) {
  mode = m;
  el("creds").hidden = ["demo", "edit"].includes(m);
  el("fields").hidden = m === "login";
  el("logout").hidden = m !== "edit";
  el("modes").hidden = m === "edit";
  el("submitProfile").textContent = {
    demo: "Open demo kitchen",
    signup: "Create account",
    edit: "Save preferences",
    login: "Log in",
  }[m];
  document
    .querySelectorAll("[data-mode]")
    .forEach((n) => n.classList.toggle("active", n.dataset.mode === m));
}
function openProfile() {
  setMode(profile ? "edit" : "demo");
  el("error").textContent = "";
  el("profile").showModal();
}
function populate(p) {
  for (const k of ["city", "diet", "address", "lat", "lng", "budget"])
    el(k).value = p[k] ?? "";
  el("remember").checked = p.remember;
  el("allergens")
    .querySelectorAll("input")
    .forEach((n) => (n.checked = p.allergens.includes(n.value)));
}
function inputProfile() {
  return {
    city: el("city").value,
    diet: el("diet").value,
    address: el("address").value,
    budget: Number(el("budget").value),
    remember: el("remember").checked,
    lat: el("lat").value ? Number(el("lat").value) : null,
    lng: el("lng").value ? Number(el("lng").value) : null,
    allergens: Array.from(
      el("allergens").querySelectorAll("input:checked"),
      (x) => x.value,
    ),
  };
}
async function sync() {
  profile = await api("/api/profile");
  populate(profile);
  el("cityLabel").textContent = profile.city;
  el("account").textContent = profile.city + " · Profile";
  if (inviteCode && location.hash) {
    if (confirm("Join this shared table?"))
      await api("/api/group/join", "POST", { invite: inviteCode });
    history.replaceState(null, "", location.pathname);
  }
  feed?.close();
  feed = new EventSource("/api/events");
  feed.addEventListener("snapshot", (e) => {
    const d = JSON.parse(e.data);
    renderCart(d.cart);
    el("orders").replaceChildren();
    if (d.orders.length) {
      el("orders").append(textNode("h3", "Your orders"));
      for (const o of d.orders) {
        const row = textNode("p", o.id + " · " + o.status.replaceAll("_", " "));
        el("orders").append(row);
        const key = o.id;
        const old = statuses.get(key);
        if (old && old !== o.status)
          el("thread").append(
            textNode(
              "p",
              key + " · " + o.status.toLowerCase().replaceAll("_", " "),
              "bubble",
            ),
          );
        statuses.set(key, o.status);
      }
    }
  });
}
const statuses = new Map();
function renderCart(c) {
  latestCart = c;
  const panel = el("cart");
  panel.replaceChildren();
  if (!c.lines.length)
    panel.append(textNode("p", "Your cart is empty.", "meta"));
  for (const d of c.lines) {
    const row = textNode("div", "", "line");
    row.append(
      textNode("strong", d.quantity + " × " + d.name),
      textNode(
        "div",
        "₹" +
          d.price +
          " each · Spice " +
          d.spice_level +
          "/5 · " +
          (d.allergens.join(", ") || "No listed allergens"),
        "meta",
      ),
    );
    if (d.mine) {
      for (const [label, q] of [
        ["−", d.quantity - 1],
        ["+", d.quantity + 1],
      ]) {
        const b = textNode("button", label);
        b.setAttribute("aria-label", label + " " + d.name);
        b.onclick = async () => {
          try {
            renderCart(
              await api("/api/cart/items", "POST", {
                dish_id: d.id,
                operation: q ? "set" : "remove",
                quantity: q || 1,
                expected_version: c.version,
              }),
            );
          } catch (e) {
            notice(e.message);
          }
        };
        row.append(b);
      }
    }
    panel.append(row);
  }
  const total = textNode("div", "", "total");
  total.append(textNode("span", "Total"), textNode("span", "₹" + c.total));
  panel.append(total);
  if (c.lines.length)
    panel.append(textNode("small", c.eta_minutes + " min · " + c.address));
  if (c.issues.length) panel.append(textNode("p", c.issues.join(", ")));
  el("checkout").disabled =
    !c.lines.length || !c.group_owner || !!c.issues.length;
}
async function send(text, action_ref) {
  if (!text.trim() || active) return;
  if (!profile) {
    el("message").value = text;
    openProfile();
    return;
  }
  active = true;
  el("message").value = "";
  el("thread").append(textNode("div", text, "bubble user"));
  const b = textNode("div", "", "bubble");
  el("thread").append(b);
  const trace = document.createElement("details");
  trace.append(textNode("summary", "Kitchen activity"));
  const answer = textNode("p", "");
  b.append(trace, answer);
  let pending = false,
    ref;
  try {
    const r = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, action_ref }),
    });
    if (!r.ok) throw Error("Chat unavailable");
    const reader = r.body.getReader(),
      decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      buf += decoder.decode(part.value, { stream: true });
      let split;
      while ((split = buf.indexOf("\n\n")) !== -1) {
        const block = buf.slice(0, split);
        buf = buf.slice(split + 2);
        const [kind, data] = block.split("\n");
        if (!data) continue;
        const value = JSON.parse(data.slice(6));
        switch (kind.slice(7)) {
          case "reply":
            answer.textContent += value;
            break;
          case "tool":
            trace.append(textNode("div", value.name + " · " + value.stage));
            break;
          case "approval":
            ref = value.action_ref;
            break;
          case "cart":
            renderCart(value);
            break;
          case "preview":
            renderCart(value);
            pending = true;
            break;
          case "error":
            answer.textContent = value.message;
            break;
        }
      }
    }
    if (pending || answer.textContent.includes("Confirm this amount again")) {
      for (const t of ["Yes", "No"]) {
        const btn = textNode("button", t);
        btn.onclick = () => {
          if (b !== el("thread").lastElementChild) return;
          send(t, ref);
        };
        b.append(btn);
      }
    }
    if (el("speak").checked && window.speechSynthesis) {
      const speech = new SpeechSynthesisUtterance(answer.textContent);
      speech.lang = "en-IN";
      speechSynthesis.speak(speech);
    }
  } catch (e) {
    answer.textContent = e.message;
  } finally {
    active = false;
    b.scrollIntoView({ block: "nearest" });
  }
}
el("account").onclick = openProfile;
el("close").onclick = () => el("profile").close();
document
  .querySelectorAll("[data-mode]")
  .forEach((n) => (n.onclick = () => setMode(n.dataset.mode)));
el("profileForm").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const creds = { email: el("email").value, password: el("password").value };
    if (mode === "edit") await api("/api/profile", "PUT", inputProfile());
    else if (mode === "demo")
      await api("/api/auth/demo", "POST", inputProfile());
    else if (mode === "login") await api("/api/auth/login", "POST", creds);
    else
      await api("/api/auth/signup", "POST", {
        ...creds,
        profile: inputProfile(),
      });
    el("password").value = "";
    await sync();
    el("profile").close();
  } catch (e) {
    el("error").textContent = e.message;
  }
};
el("city").onchange = () => {
  el("lat").value = "";
  el("lng").value = "";
};
el("logout").onclick = async () => {
  await api("/api/auth/logout", "POST");
  location.reload();
};
el("composer").onsubmit = (e) => {
  e.preventDefault();
  send(el("message").value);
};
el("message").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    send(el("message").value);
  }
};
document
  .querySelectorAll("[data-prompt]")
  .forEach((n) => (n.onclick = () => send(n.dataset.prompt)));
el("checkout").onclick = () => send("Review cart");
el("invite").onclick = async () => {
  if (!profile) return openProfile();
  try {
    const { invite } = await api("/api/group", "POST");
    const url = location.origin + "/#invite=" + invite;
    el("inviteOut").textContent = url;
    await navigator.clipboard?.writeText(url);
    notice("Invite link ready");
  } catch (e) {
    notice(e.message);
  }
};
el("leave").onclick = async () => {
  try {
    await api("/api/group", "DELETE");
    el("inviteOut").textContent = "";
    notice("Shared table closed or left");
  } catch (e) {
    notice(e.message);
  }
};
el("voice").onclick = () => {
  const Voice = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Voice)
    return notice("Speech recognition is unavailable in this browser.");
  const v = new Voice();
  v.lang = "en-IN";
  v.onresult = (e) => (el("message").value = e.results[0][0].transcript);
  v.onerror = (e) => notice(e.error);
  v.start();
  notice("Listening…");
};
(async () => {
  const meta = await api("/api/catalogue");
  for (const c of meta.cities) el("city").append(new Option(c, c));
  for (const a of meta.allergens) {
    const l = textNode("label", "");
    const i = document.createElement("input");
    i.type = "checkbox";
    i.value = a;
    l.append(i, " " + a.replace("_", " "));
    el("allergens").append(l);
  }
  try {
    await sync();
  } catch {
    if (inviteCode) openProfile();
  }
})();
