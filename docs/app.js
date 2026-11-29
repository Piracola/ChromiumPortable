(function () {
  var root = document.documentElement;

  var header = document.querySelector("[data-header]");
  if (header) {
    var syncHeader = function () {
      header.dataset.stuck = window.scrollY > 16 ? "true" : "false";
    };
    syncHeader();
    window.addEventListener("scroll", syncHeader, { passive: true });
  }

  var menus = Array.prototype.slice.call(document.querySelectorAll("[data-menu]"));
  if (menus.length) {
    var closeMenu = function (menu) {
      menu.dataset.open = "false";
      var trigger = menu.querySelector("[data-menu-trigger]");
      if (trigger) {
        trigger.setAttribute("aria-expanded", "false");
      }
    };
    var closeAll = function (except) {
      menus.forEach(function (menu) {
        if (menu !== except) {
          closeMenu(menu);
        }
      });
    };

    menus.forEach(function (menu) {
      var trigger = menu.querySelector("[data-menu-trigger]");
      if (!trigger) {
        return;
      }
      trigger.addEventListener("click", function (event) {
        event.stopPropagation();
        var willOpen = menu.dataset.open !== "true";
        closeAll(menu);
        menu.dataset.open = willOpen ? "true" : "false";
        trigger.setAttribute("aria-expanded", willOpen ? "true" : "false");
      });
      menu.addEventListener("click", function (event) {
        if (event.target.closest(".menu__item")) {
          closeMenu(menu);
        }
      });
    });

    document.addEventListener("click", function (event) {
      if (!event.target.closest("[data-menu]")) {
        closeAll(null);
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        closeAll(null);
      }
    });
  }

  var filters = Array.prototype.slice.call(document.querySelectorAll("[data-filter]"));
  var cards = Array.prototype.slice.call(document.querySelectorAll(".build-group[data-family]"));
  if (!filters.length || !cards.length) {
    return;
  }

  var apply = function (value) {
    filters.forEach(function (button) {
      var active = button.dataset.filter === value;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
    });
    cards.forEach(function (card) {
      var visible = value === "all" || card.dataset.family === value;
      card.classList.toggle("is-hidden", !visible);
    });
  };

  filters.forEach(function (button) {
    button.addEventListener("click", function () {
      apply(button.dataset.filter);
    });
  });
})();
