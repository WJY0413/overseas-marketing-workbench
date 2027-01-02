"use strict";
const setup = document.querySelector("#setup");
document.querySelector(".error")?.focus();
if (setup) {
  const fields = setup.elements;
  const sending = fields.namedItem("action").value === "send";
  const save = setup.querySelector(".primary");
  const caption = save.textContent;
  setup.addEventListener("submit", () => {
    save.disabled = true;
    save.textContent = "正在保存…";
  });
  window.addEventListener("pageshow", () => {
    save.disabled = false;
    save.textContent = caption;
  });
  const reset = document.querySelector("#reset-note");
  const clearSecret = () => {
    if (!fields.password.value) return;
    fields.password.value = "";
    reset.textContent = "连接信息已变更，请重新填写授权码。";
  };
  fields.password.addEventListener("input", () => { reset.textContent = ""; });
  document.querySelector("#feishu").onclick = () => {
    const host = sending ? "smtp.feishu.cn" : "imap.feishu.cn";
    if (fields.host.value !== host || fields.port.value !== (sending ? "465" : "993")) clearSecret();
    fields.host.value = host;
    fields.port.value = sending ? "465" : "993";
    fields.host.focus();
  };
  for (const input of [fields.host, fields.email, fields.username, fields.port]) {
    input.addEventListener("input", clearSecret);
  }
  window.addEventListener("pagehide", () => { fields.password.value = ""; });
  if (sending) {
    const windows = document.querySelector("#windows");
    const add = document.querySelector("#add");
    const preview = document.querySelector("#preview");
    const update = () => {
      const other = fields.zone.value === "other";
      document.querySelector("#custom").hidden = fields.custom_zone.disabled = !other;
      const zone = other ? fields.custom_zone.value : fields.zone.selectedOptions[0].textContent.split(" · ")[0];
      const mode = fields.mode.value;
      for (const label of setup.querySelectorAll("[data-mode]")) {
        label.hidden = label.querySelector("input").disabled = label.dataset.mode !== mode;
      }
      const ranges = Array.from(windows.children, (node, index) => {
        const [start, end] = node.querySelectorAll("input");
        const remove = node.querySelector("button");
        start.setAttribute("aria-label", "时段 " + (index + 1) + " 开始");
        end.setAttribute("aria-label", "时段 " + (index + 1) + " 结束");
        remove.setAttribute("aria-label", "移除时段 " + (index + 1));
        remove.disabled = windows.childElementCount === 1;
        return [start.value, end.value];
      }).sort();
      add.disabled = ranges.length >= 8;
      if (ranges.some(([a,b],i) => !a || !b || a >= b || (i && a <= ranges[i-1][1]))) {
        preview.textContent = "请补齐时段，确保结束晚于开始，时段之间留有间隔。";
        return;
      }
      const minutes = mode === "fixed" ? "固定 " + fields.fixed.value :
        "随机 " + fields.low.value + "–" + fields.high.value;
      preview.textContent = zone + " · " + ranges.map(x => x.join("–")).join("、") +
        " · 每日最多 " + fields.daily.value + " 封 · 间隔 " + minutes + " 分钟";
    };
    add.onclick = () => {
      if (windows.childElementCount >= 8) return;
      const node = windows.firstElementChild.cloneNode(true);
      node.querySelectorAll("input").forEach(input => { input.value = ""; });
      windows.append(node);
      update();
      node.querySelector("input").focus();
    };
    windows.onclick = e => {
      if (!e.target.matches(".remove") || windows.childElementCount <= 1) return;
      e.target.parentElement.remove();
      update();
      add.focus();
    };
    setup.addEventListener("input", update);
    setup.addEventListener("change", update);
    update();
  }
}
