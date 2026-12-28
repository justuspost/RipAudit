(function () {
  var tip = document.createElement("div");
  tip.className = "hover-tip";
  tip.hidden = true;
  tip.setAttribute("role", "tooltip");
  document.body.appendChild(tip);

  function place(mark) {
    var source = mark.querySelector(".popup");
    if (!source) return;
    tip.replaceChildren();
    Array.from(source.childNodes).forEach(function (node) {
      tip.appendChild(node.cloneNode(true));
    });
    tip.hidden = false;
    var box = mark.getBoundingClientRect();
    var size = tip.getBoundingClientRect();
    var left = Math.max(12, Math.min(box.left, window.innerWidth - size.width - 12));
    var top = box.bottom + 8;
    if (top + size.height > window.innerHeight - 8) {
      top = Math.max(8, box.top - size.height - 8);
    }
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }

  function hide(mark, event) {
    if (mark && !mark.contains(event.relatedTarget)) tip.hidden = true;
  }

  document.addEventListener("mouseover", function (event) {
    var mark = event.target.closest && event.target.closest(".result");
    if (mark) place(mark);
  });
  document.addEventListener("mouseout", function (event) {
    var mark = event.target.closest && event.target.closest(".result");
    hide(mark, event);
  });
  document.addEventListener("focusin", function (event) {
    var mark = event.target.closest && event.target.closest(".result");
    if (mark) place(mark);
  });
  document.addEventListener("focusout", function (event) {
    var mark = event.target.closest && event.target.closest(".result");
    hide(mark, event);
  });
})();

(function () {
  // A checkbox or menu marked data-submit saves as soon as it changes.
  document.addEventListener("change", function (event) {
    if (event.target.matches("[data-submit]")) event.target.form.submit();
  });

  var live = document.querySelector("[data-refresh]");
  if (live) {
    setTimeout(function () {
      location.reload();
    }, Number(live.dataset.refresh) * 1000);
  }
})();
