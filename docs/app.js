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

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var narrow = window.matchMedia("(max-width: 640px)");

  var wheel = document.querySelector("[data-wheel]");
  if (wheel) {
    var track = wheel.querySelector("[data-wheel-track]");
    var originals = Array.prototype.slice.call(track.children);
    var offset = 0;
    var setWidth = 0;
    var paused = false;
    var visible = true;
    var raf = 0;
    var lastFrame = 0;

    var copies = 1;

    var cloneAll = function () {
      originals.forEach(function (el) {
        var copy = el.cloneNode(true);
        copy.classList.add("wheel__item--clone");
        copy.setAttribute("aria-hidden", "true");
        copy.tabIndex = -1;
        track.appendChild(copy);
      });
      copies += 1;
    };

    var measure = function () {
      var guard = 0;
      while (track.scrollWidth < wheel.clientWidth * 1.2 && guard < 4) {
        cloneAll();
        guard += 1;
      }
      setWidth = track.scrollWidth / copies;
    };

    var frame = function (now) {
      var dt = lastFrame ? Math.min(0.05, (now - lastFrame) / 1000) : 0.016;
      lastFrame = now;
      if (visible && !paused && setWidth > 0) {
        offset += 40 * dt;
        if (offset >= setWidth) {
          offset -= setWidth;
        }
        track.style.transform = "translate3d(" + (-offset).toFixed(2) + "px,0,0)";
      }
      raf = requestAnimationFrame(frame);
    };

    if (!narrow.matches) {
      cloneAll();
      measure();
      wheel.addEventListener("pointerenter", function () {
        paused = true;
      });
      wheel.addEventListener("pointerleave", function () {
        paused = false;
      });
      if ("IntersectionObserver" in window) {
        new IntersectionObserver(
          function (entries) {
            visible = entries[0].isIntersecting;
          },
          { threshold: 0 }
        ).observe(wheel);
      }
      var resizeTimer = 0;
      window.addEventListener("resize", function () {
        window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(measure, 150);
      });
      if (!reduceMotion) {
        raf = requestAnimationFrame(frame);
      }
    }
  }

  var asciiHosts = Array.prototype.slice.call(document.querySelectorAll("[data-ascii]"));
  asciiHosts.forEach(mountAscii);

  function mountAscii(asciiHost) {
    var glyph = new Image();
    glyph.src = asciiHost.getAttribute("data-icon");
    var mount = function () {
      var canvas = document.createElement("canvas");
      canvas.style.position = "absolute";
      asciiHost.appendChild(canvas);
      var ctx = canvas.getContext("2d");
      var ramp = "·:;+=xX%#@";
      var cell = 8;
      // 浏览器 Ctrl+± 缩放会改 devicePixelRatio，resize 时跟着重取，否则画布会糊
      var dpr = Math.min(1.5, window.devicePixelRatio || 1);
      var parts = [];
      var pointer = { x: -9999, y: -9999, active: false };
      var running = true;
      var asciiFrame = 0;

      var build = function () {
        var w = asciiHost.clientWidth;
        var h = asciiHost.clientHeight;
        if (!w || !h) {
          return false;
        }
        // 画布 = 宿主 + 四边余量，余量是粒子被鼠标推开的飞行场。
        // 水平余量按视口里真实剩的宽度给（左右分别算），所以画布永远不会把文档顶出横向滚动条；
        // 墨迹始终以宿主中心为中心，余量左右不等也不影响观感。
        dpr = Math.min(1.5, window.devicePixelRatio || 1);
        var compact = w < 240;
        cell = compact ? 6 : 8;
        var want = w * (compact ? 0.15 : 0.45);
        var box = asciiHost.getBoundingClientRect();
        var viewW = document.documentElement.clientWidth;
        var padL = Math.min(want, Math.max(0, box.left - 4));
        var padR = Math.min(want, Math.max(0, viewW - box.right - 4));
        var padY = want;
        var cw = w + padL + padR;
        var ch = h + padY * 2;
        canvas.width = Math.round(cw * dpr);
        canvas.height = Math.round(ch * dpr);
        canvas.style.width = cw + "px";
        canvas.style.height = ch + "px";
        canvas.style.left = -padL + "px";
        canvas.style.top = -padY + "px";
        var cols = Math.max(8, Math.ceil(cw / cell));
        var rows = Math.max(8, Math.ceil(ch / cell));
        var off = document.createElement("canvas");
        off.width = cols;
        off.height = rows;
        var octx = off.getContext("2d");
        var size = (Math.min(w, h) / cell) * 0.96;
        octx.drawImage(
          glyph,
          (padL + w / 2) / cell - size / 2,
          (padY + h / 2) / cell - size / 2,
          size,
          size
        );
        var data = octx.getImageData(0, 0, cols, rows).data;
        parts = [];
        var lo = 1;
        var hi = 0;
        for (var s0 = 0; s0 < data.length; s0 += 4) {
          if (data[s0 + 3] < 40) {
            continue;
          }
          var l0 = (data[s0] * 0.299 + data[s0 + 1] * 0.587 + data[s0 + 2] * 0.114) / 255;
          if (l0 < lo) {
            lo = l0;
          }
          if (l0 > hi) {
            hi = l0;
          }
        }
        var span = hi - lo || 1;
        for (var y = 0; y < rows; y++) {
          for (var x = 0; x < cols; x++) {
            var i = (y * cols + x) * 4;
            if (data[i + 3] < 40) {
              continue;
            }
            var lum = (data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114) / 255;
            var norm = Math.min(1, Math.max(0, (lum - lo) / span));
            var index = Math.min(ramp.length - 1, Math.floor((1 - norm) * ramp.length));
            var px = (x + 0.5) * cell;
            var py = (y + 0.5) * cell;
            parts.push({
              hx: px,
              hy: py,
              x: px,
              y: py,
              vx: 0,
              vy: 0,
              ch: ramp[index],
              color:
                "rgba(" +
                Math.round(data[i] * 0.82) +
                "," +
                Math.round(data[i + 1] * 0.82) +
                "," +
                Math.round(data[i + 2] * 0.82) +
                ",0.92)",
            });
          }
        }
        return true;
      };

      var paint = function () {
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        ctx.font = "600 " + (cell - 1) + "px ui-monospace, Menlo, Consolas, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        for (var i = 0; i < parts.length; i++) {
          var p = parts[i];
          ctx.fillStyle = p.color;
          ctx.fillText(p.ch, p.x, p.y);
        }
      };

      var tick = function () {
        var radius = 120;
        var moving = false;
        var radius2 = radius * radius;
        for (var i = 0; i < parts.length; i++) {
          var p = parts[i];
          if (pointer.active) {
            var dx = p.x - pointer.x;
            var dy = p.y - pointer.y;
            var d2 = dx * dx + dy * dy;
            if (d2 < radius2) {
              var d = Math.sqrt(d2) || 0.001;
              var force = (1 - d / radius) * 1.05;
              p.vx += (dx / d) * force;
              p.vy += (dy / d) * force;
            }
          }
          p.vx += (p.hx - p.x) * 0.012;
          p.vy += (p.hy - p.y) * 0.012;
          p.vx *= 0.935;
          p.vy *= 0.935;
          p.x += p.vx;
          p.y += p.vy;
          if (!moving && (p.vx * p.vx + p.vy * p.vy > 0.0025)) {
            moving = true;
          }
        }
        if (moving || pointer.active) {
          paint();
        }
        asciiFrame = requestAnimationFrame(tick);
      };

      var host = asciiHost.parentElement;
      host.addEventListener("pointermove", function (event) {
        var rect = canvas.getBoundingClientRect();
        pointer.x = event.clientX - rect.left;
        pointer.y = event.clientY - rect.top;
        pointer.active = true;
      });
      host.addEventListener("pointerleave", function () {
        pointer.active = false;
      });

      if ("IntersectionObserver" in window) {
        new IntersectionObserver(
          function (entries) {
            var on = entries[0].isIntersecting;
            if (on === running) {
              return;
            }
            running = on;
            if (running && !reduceMotion) {
              asciiFrame = requestAnimationFrame(tick);
            } else {
              cancelAnimationFrame(asciiFrame);
            }
          },
          { threshold: 0 }
        ).observe(asciiHost);
      }

      var resizeTimer = 0;
      window.addEventListener("resize", function () {
        window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(function () {
          if (build()) {
            paint();
          }
        }, 200);
      });

      if (!build()) {
        return;
      }
      paint();
      if (reduceMotion) {
        return;
      }
      asciiFrame = requestAnimationFrame(tick);
    };

    if (glyph.decode) {
      glyph.decode().then(mount, function () {});
    } else {
      glyph.onload = mount;
    }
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
