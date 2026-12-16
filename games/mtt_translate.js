/*:
 * @target MZ
 * @plugindesc 遊戲翻譯中心：文字顯示時換成譯文（由 MTool翻譯器 自動安裝）
 * @param server
 * @text 翻譯伺服器
 * @desc 遊戲翻譯中心的位址
 * @default http://127.0.0.1:6000/translate
 * @param font
 * @text 字型
 * @desc 整個遊戲統一用這個字型；填 none 就用遊戲原本的字型
 * @default Microsoft JhengHei
 * @help
 * 譯文存在 index.html 旁邊的 mtt_translation.json（{"原文": "譯文"}），可直接編輯。
 * 安裝時整款遊戲已經先翻好，玩的時候不用開翻譯中心。
 * 翻譯檔沒有的句子送到遊戲翻譯中心翻譯（有開的話），翻好存回翻譯檔，下次直接用。
 * - 對話：等翻譯回來再顯示（最多 3 秒），遊戲不會卡住。
 * - 選單、名稱：先顯示原文，翻譯回來後自動重畫。
 * 翻譯中心沒開時照常顯示原文（翻譯檔裡有的照樣會翻），不影響遊戲。
 * 移除：還原 js/plugins.js.mtt-backup，或在外掛管理關掉 MTT_Translate。
 */
// 刻意用 ES5 語法：舊版 RPG Maker MV 內建的 NW.js 不支援箭頭函式、const 等新語法。
// 用 Node 的 http 而不是 XHR：NW.js 的遊戲頁面（chrome-extension://）不允許 XHR 連本機。
(function () {
    "use strict";
    var MESSAGE_WAIT = 3000;      // 對話最多等翻譯幾毫秒，超過先顯示原文
    var OFFLINE_RETRY = 15000;    // 翻譯中心連不上時，隔多久再試（毫秒）
    var REQUEST_TIMEOUT = 30000;
    var REFRESH_DELAY = 300;      // 譯文陸續回來時，最多每隔多久重畫一次選單（毫秒）
    var MAX_FAILED = 2000;        // 記住翻失敗的句子避免重送；超過就清空，不讓記憶體一直長
    var KANA = /[ぁ-ヿ]/; // 有假名才送翻譯：已經是中文的文字不會被再翻一次
    var CJK = /[ぁ-ヿ㐀-鿿]/;

    var params = (typeof PluginManager !== "undefined" && PluginManager.parameters("MTT_Translate")) || {};
    var SERVER = params.server || "http://127.0.0.1:6000/translate";

    var fs = null, http = null, agent = null, file = "";
    try {
        fs = require("fs");
        http = require("http");
        agent = new http.Agent({ keepAlive: true, maxSockets: 4 });
        var path = require("path");
        // 跟 RPG Maker 存檔用同一個位置算法：index.html 所在的資料夾
        file = path.join(path.dirname(process.mainModule.filename), "mtt_translation.json");
    } catch (e) {
        fs = http = null;  // 不是 NW.js（例如瀏覽器版）：不翻譯，遊戲照常
    }

    var map = Object.create(null);
    try {
        if (fs && fs.existsSync(file)) {
            var loaded = JSON.parse(fs.readFileSync(file, "utf8"));
            for (var k in loaded) {
                // 譯文跟原文一樣又有假名＝當時沒翻成，當作沒有，讓翻譯中心有機會重翻
                if (typeof loaded[k] === "string" && !(loaded[k] === k && KANA.test(k))) map[k] = loaded[k];
            }
        }
    } catch (e) {
        console.warn("[MTT] 翻譯檔讀取失敗，這次只用翻譯中心：", e);
    }
    var outputs = Object.create(null);  // 已經是譯文的字串，不要再翻
    for (var key in map) outputs[map[key]] = true;
    var pending = Object.create(null);  // 原文 → 開始送出的時間
    var failed = Object.create(null), failedCount = 0;
    var online = false;           // 翻譯中心有回應過才讓對話等它；沒開的話一刻都不等
    var offlineUntil = 0, dirty = false, needRefresh = false, lastRefresh = 0;

    function remember(text, translated) {
        map[text] = translated;
        outputs[translated] = true;
        dirty = true;
    }

    function markFailed(text) {
        if (++failedCount > MAX_FAILED) { failed = Object.create(null); failedCount = 0; }
        failed[text] = true;
    }

    // 查一行；查不到時去掉頭尾空白再查（縮排保留）
    function lookupLine(line) {
        var hit = map[line];
        if (hit !== undefined) return hit;
        var t = line.trim();
        hit = t !== line ? map[t] : undefined;
        return hit === undefined ? undefined : line.replace(t, function () { return hit; });
    }

    // 遊戲把幾段文字接起來顯示（「\\C[2]報酬：\\C[0]くすり 3」）時整句查不到：以控制碼為界分段查，再不行以數字、括號為界。
    // 有一段查不到就整句放棄，免得半中半日
    var SEPARATORS = [/(\\+[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|\\[^A-Za-z])/, /([\s\d:：,.\/／%％+＋\-()（）\[\]【】「」『』・]+)/];
    function findLine(line) {
        if (!KANA.test(line)) return lookupLine(line);
        var t = lookupParts(line, 0);
        return t === undefined ? fromTemplate(line) : t;
    }

    // 外掛拿範本填入名稱、數量後才顯示（「_nameを_num個手に入れた！」「%1は%2を覚えた！」「タイム　\V[3]」）：比對譯文檔裡的範本，
    // 填進去的部分另外查譯文。固定的字太少的範本會誤中別的句子，不用
    var HOLE = /_[a-z]+\d*|%\d|\\[Vv]\[\d+\]/g, templates = null;
    function templateList() {
        if (templates) return templates;
        templates = [];
        for (var key in map) {
            if (key.search(HOLE) < 0 || !KANA.test(key)) continue;
            var from = key.split(/\\n(?![A-Za-z<\[])|\n/), to = map[key].split(/\\n(?![A-Za-z<\[])|\n/);
            for (var i = 0; from.length === to.length && i < from.length; i++) {
                if (from[i].search(HOLE) < 0 || !KANA.test(from[i]) ||
                    from[i].replace(HOLE, "").replace(/\\[A-Za-z]+(\[[^\]]*\])?/g, "").replace(/[^A-Za-z0-9ぁ-ヿ㐀-鿿]/g, "").length < 3) continue;
                var rx = from[i].split(HOLE).map(function (s) { return s.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&"); }).join("(.+?)");
                templates.push({ rx: new RegExp("^((?:\\\\[A-Za-z]+\\[[^\\]]*\\])*)" + rx + "$"), holes: from[i].match(HOLE), to: to[i] });
            }
        }
        return templates;
    }
    function fromTemplate(line) {
        var list = templateList();
        for (var i = 0; i < list.length; i++) {
            var m = list[i].rx.exec(line);
            if (!m) continue;
            var values = {};
            for (var j = 0; j < list[i].holes.length; j++) {
                var v = lookupParts(m[j + 2], 0);
                values[list[i].holes[j]] = v === undefined ? m[j + 2] : v;
            }
            return m[1] + list[i].to.replace(HOLE, function (h) { return h in values ? values[h] : h; });
        }
        return undefined;
    }
    function lookupParts(text, level) {
        var hit = lookupLine(text);
        if (hit !== undefined || !KANA.test(text) || outputs[text]) return hit === undefined ? text : hit;
        if (level === SEPARATORS.length) return undefined;
        var parts = text.split(SEPARATORS[level]);    // 奇數格是分隔的部分，照原樣留著
        for (var i = 0; i < parts.length; i += 2) {
            var part = lookupParts(parts[i], level + 1);
            var colon = part === undefined && /^\s*([:：])/.exec(parts[i + 1] || "");   // 「スキルP：」後面接數字：譯文檔裡的標籤連著冒號
            if (colon) part = lookupLine(parts[i] + colon[1]);
            if (part === undefined) return undefined;
            parts[i] = colon ? part.replace(/\s*[:：]$/, "") : part;
        }
        return parts.join("");
    }

    // 有的外掛在顯示前就把長句斷成幾行：跟後面的行接回去查，譯文再照原本的行寬斷開
    var CODE = /\\+[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|\\[^A-Za-z]/g;
    function wrap(text, width, count) {
        var tokens = text.match(/\\+[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|\\[^A-Za-z]|[\s\S]/g) || [], out = [""], used = 0;
        for (var i = 0; i < tokens.length; i++) {
            if (tokens[i].length === 1) {
                // 標點不放行首
                if (used >= width && out.length < count && !/[、。，．！？!?…）」』】]/.test(tokens[i])) { out.push(""); used = 0; }
                used++;
            }
            out[out.length - 1] += tokens[i];
        }
        return out;
    }
    function rejoin(lines) {
        var out = [];
        for (var i = 0; i < lines.length; i++) {
            var hit = undefined, n = 1;
            if (KANA.test(lines[i]) && findLine(lines[i]) === undefined) {
                var joined = lines[i].trim(), width = 0;
                for (n = 2; n <= 4 && i + n <= lines.length; n++) {
                    joined += lines[i + n - 1].trim();
                    hit = lookupLine(joined);
                    if (hit !== undefined) break;
                }
                if (hit !== undefined) {
                    for (var j = i; j < i + n; j++) width = Math.max(width, lines[j].replace(CODE, "").length);
                    wrap(hit, width, n).forEach(function (s) { outputs[s] = true; out.push(s); });
                    i += n - 1;
                    continue;
                }
            }
            out.push(lines[i]);
        }
        return out;
    }

    // 翻譯檔裡找得到就回傳譯文；整段沒有但每一行都有就逐行換；找不到回傳 undefined
    function lookup(text) {
        var hit = text.indexOf("\n") < 0 ? findLine(text) : lookupLine(text);
        if (hit !== undefined) return hit;
        if (outputs[text]) return text;
        if (text.indexOf("\n") >= 0) {
            var lines = rejoin(text.split("\n"));
            for (var i = 0; i < lines.length; i++) {
                var t = findLine(lines[i]);
                if (t !== undefined) lines[i] = t;
                else if (CJK.test(lines[i]) && !outputs[lines[i]]) return undefined;
            }
            return lines.join("\n");
        }
        return undefined;
    }

    // 遊戲執行中才組出來的句子（「%1は%2を手に入れた」填入名稱後）：把裡面的角色、道具等名稱換成譯名
    var names = null;
    function nameList() {
        if (names) return names;
        var tables = [window.$dataActors, window.$dataEnemies, window.$dataSkills, window.$dataItems,
            window.$dataWeapons, window.$dataArmors, window.$dataStates];
        var found = Object.create(null);
        for (var i = 0; i < tables.length; i++) {
            if (!tables[i]) return [];  // 資料還沒載完：下次再建
            for (var j = 0; j < tables[i].length; j++) {
                var n = tables[i][j] && tables[i][j].name;
                if (n && n.length >= 2 && map[n] !== undefined && map[n] !== n) found[n] = true;
            }
        }
        names = Object.keys(found).sort(function (a, b) { return b.length - a.length; });  // 長的先換
        return names;
    }

    // 沒有完整譯文時盡量補：多行的逐行換，再換名稱；名稱換完仍有假名就不換，免得半中半日
    function patch(text) {
        return rejoin(text.split("\n")).map(function (line) {
            var t = findLine(line);
            if (t !== undefined) return t;
            if (!CJK.test(line)) return line;
            var out = line, list = nameList();
            for (var i = 0; i < list.length; i++) {
                if (out.indexOf(list[i]) >= 0) out = out.split(list[i]).join(map[list[i]]);
            }
            return KANA.test(out) ? line : out;
        }).join("\n");
    }

    function needsRemote(text) {
        return typeof text === "string" && text.length >= 2 && KANA.test(text) && lookup(text) === undefined &&
            !failed[text] && !!http && Date.now() >= offlineUntil;
    }

    function request(text) {
        if (pending[text] || !needsRemote(text)) return;
        pending[text] = Date.now();
        var done = false;
        function finish(translated) {
            if (done) return;
            done = true;
            delete pending[text];
            if (translated === null) return;
            remember(text, translated);
            needRefresh = true;
        }
        try {
            var req = http.get(SERVER + "?from=ja&to=zh-TW&text=" + encodeURIComponent(text), { agent: agent }, function (res) {
                online = true;
                var body = "";
                res.setEncoding("utf8");
                res.on("data", function (c) { body += c; });
                res.on("end", function () {
                    if (res.statusCode === 200) return finish(body);
                    markFailed(text);  // 翻譯失敗：這次遊戲裡不再重送
                    finish(null);
                });
            });
            req.setTimeout(REQUEST_TIMEOUT, function () { req.abort(); });
            req.on("error", function () {
                online = false;
                offlineUntil = Date.now() + OFFLINE_RETRY;  // 翻譯中心沒開
                finish(null);
            });
        } catch (e) {
            finish(null);
        }
    }

    // 開遊戲時先看翻譯中心有沒有開
    try {
        if (http) http.get(SERVER, function (res) { online = true; res.resume(); }).on("error", function () { offlineUntil = Date.now() + OFFLINE_RETRY; });
    } catch (e) { /* 連不上就當作沒開 */ }

    // 名牌控制碼 \\n<名字>、\\nc<名字>、\\nr<名字>：控制碼不送翻譯，裡面的名字在這裡換
    function nameTags(text) {
        return text.replace(/(\\n[cr]?<)([^<>]+)>/gi, function (whole, code, name) {
            var t = lookup(name);
            return t === undefined ? whole : code + t + ">";
        });
    }

    function translate(text) {
        if (typeof text !== "string" || text.length < 2 || !CJK.test(text)) return text;
        if (text.indexOf("\x1b") >= 0) {    // 外掛已經把控制碼的 \ 換成 ESC：換回來查，查到就交給遊戲重新展開
            var plain = text.replace(/\x1b/g, "\\"), translated = translate(plain);
            return translated === plain ? text : translated;
        }
        var t = lookup(text);
        if (t !== undefined) return nameTags(t);
        request(text);  // 背景翻譯，這次先顯示補得到的部分
        return nameTags(patch(text));
    }

    function save() {
        if (!dirty || !fs) return;
        dirty = false;
        try {
            var tmp = file + ".tmp";
            fs.writeFileSync(tmp, JSON.stringify(map, null, 1));
            fs.renameSync(tmp, file);  // 先寫暫存檔再取代：存到一半當掉也不會弄壞翻譯檔
        } catch (e) {
            dirty = true;
            console.warn("[MTT] 翻譯檔存檔失敗：", e);
        }
    }
    setInterval(save, 5000);
    window.addEventListener("beforeunload", save);

    // ---------------------------------------------------------------- 接到遊戲上

    // 台詞存在變數裡、用 \V[n] 顯示：展開時換成譯文。變數的值不動（遊戲可能拿來比對，也會存進存檔）
    function variables(text) {
        if (typeof text !== "string" || typeof $gameVariables === "undefined" || !$gameVariables) return text;
        return text.replace(/\\V\[(\d+)\]/gi, function (code, n) {
            var v = $gameVariables.value(Number(n));
            var t = typeof v === "string" && KANA.test(v) ? lookup(v) : undefined;
            return t === undefined ? code : t;
        });
    }

    // 對話、說明、選項都會經過 convertEscapeCharacters；選單、名稱、道具走 drawText
    // 有的外掛先抓住原版函式再覆寫子類別（常見：Window_Message），只包 Window_Base 會被繞過，所以覆寫過的類別都包
    function wrapText(proto, key) {
        if (!Object.prototype.hasOwnProperty.call(proto, key)) return;
        var original = proto[key];
        proto[key] = function () {
            var args = Array.prototype.slice.call(arguments);
            args[0] = translate(args[0]);
            if (key !== "convertEscapeCharacters") return original.apply(this, args);
            args[0] = variables(args[0]);
            // 多語言外掛在這裡才把「#{key}」換成日文台詞：展開後還有假名就再查一次
            var out = original.apply(this, args);
            return typeof out === "string" && out !== args[0] && KANA.test(out) ? translate(out) : out;
        };
    }
    Object.getOwnPropertyNames(window).forEach(function (n) {
        var c = /^Window_/.test(n) ? window[n] : null;
        if (typeof c !== "function" || !c.prototype) return;
        wrapText(c.prototype, "convertEscapeCharacters");
        wrapText(c.prototype, "drawText");
    });

    // \N[1]、\P[1] 在控制碼展開時才填入名字
    ["actorName", "partyMemberName"].forEach(function (key) {
        var original = Window_Base.prototype[key];
        if (!original) return;
        Window_Base.prototype[key] = function () { return translate(original.apply(this, arguments)); };
    });
    // 系統用語與訊息範本（「%1は%2の経験値を獲得！」）：要在填入數值前換。
    // 指令名稱（command）不在這裡換：戰鬥外掛會拿它比對、挑圖檔，換掉會找不到圖而當掉；畫到畫面上時自然會換
    if (typeof TextManager !== "undefined") {
        ["basic", "param", "message"].forEach(function (key) {
            var original = TextManager[key];
            if (!original) return;
            TextManager[key] = function () { return translate(original.apply(this, arguments)); };
        });
    }
    // 技能、狀態的戰鬥訊息只拿來顯示，載入時直接換掉；名稱不動（外掛可能拿名稱來比對）
    if (typeof DataManager !== "undefined" && DataManager.onLoad) {
        var onLoad = DataManager.onLoad;
        DataManager.onLoad = function (object) {
            onLoad.apply(this, arguments);
            if (!object || (object !== window.$dataSkills && object !== window.$dataStates)) return;
            for (var i = 0; i < object.length; i++) {
                for (var n = 1; object[i] && n <= 4; n++) {
                    var t = object[i]["message" + n] && lookup(object[i]["message" + n]);
                    if (t) object[i]["message" + n] = t;
                }
            }
        };
    }
    // 遊戲的日文字型缺很多繁體字，缺的由系統另外補：同一行混兩種字型會忽大忽小。整行統一用繁中字型
    var FONT = params.font || "Microsoft JhengHei";
    if (FONT !== "none" && typeof Bitmap !== "undefined" && Bitmap.prototype._makeFontNameText) {
        var makeFont = Bitmap.prototype._makeFontNameText;
        Bitmap.prototype._makeFontNameText = function () {
            var face = this.fontFace;
            this.fontFace = '"' + FONT + '", ' + face;
            try { return makeFont.apply(this, arguments); } finally { this.fontFace = face; }
        };
    }
    // 標題畫面與其他外掛直接畫在圖上、畫在畫布上的字（自製標題選單直接畫指令名稱）：只查翻譯檔，不送翻譯
    function drawn(proto, key) {
        if (!proto || !proto[key]) return;
        var original = proto[key];
        proto[key] = function (text) {
            if (typeof text === "string" && text.length >= 2 && CJK.test(text)) {
                var t = lookup(text);
                if (t !== undefined) arguments[0] = t;
            }
            // 直接畫在畫布上的字沒經過 Bitmap 的字型設定：換上同一套繁中字型，免得跟其他地方的字不一樣
            var font = this.font;
            if (FONT !== "none" && typeof font === "string" && font.indexOf(FONT) < 0 && CJK.test(arguments[0])) {
                this.font = font.replace(/(\d+(?:\.\d+)?(?:px|pt|em)(?:\/\S+)?\s+)/, '$1"' + FONT + '", ');
                try { return original.apply(this, arguments); } finally { this.font = font; }
            }
            return original.apply(this, arguments);
        };
    }
    if (typeof Bitmap !== "undefined") drawn(Bitmap.prototype, "drawText");
    if (typeof CanvasRenderingContext2D !== "undefined") {
        drawn(CanvasRenderingContext2D.prototype, "fillText");
        drawn(CanvasRenderingContext2D.prototype, "strokeText");
    }

    // 對話開始前先把整段與選項送去翻，回來（或逾時）才開始顯示：玩家看到的就是譯文
    if (typeof Window_Message !== "undefined") {
        var canStart = Window_Message.prototype.canStart;
        Window_Message.prototype.canStart = function () {
            if (!canStart.call(this)) return false;
            var texts = [$gameMessage.allText()].concat($gameMessage.choices ? $gameMessage.choices() : []);
            var waiting = false;
            for (var i = 0; i < texts.length; i++) {
                request(texts[i]);
                var since = pending[texts[i]];
                if (online && since && Date.now() - since < MESSAGE_WAIT) waiting = true;
            }
            return !waiting;
        };
    }

    // 選單類視窗的譯文陸續回來時重畫（只動可選擇的清單與說明，不碰對話與捲動文字）
    if (typeof Scene_Base !== "undefined") {
        var sceneUpdate = Scene_Base.prototype.update;
        Scene_Base.prototype.update = function () {
            sceneUpdate.call(this);
            if (!needRefresh || Date.now() - lastRefresh < REFRESH_DELAY) return;
            needRefresh = false;
            lastRefresh = Date.now();
            var layer = this._windowLayer;
            var list = layer && layer.children ? layer.children : [];
            for (var i = 0; i < list.length; i++) {
                var w = list[i];
                var menu = (typeof Window_Selectable !== "undefined" && w instanceof Window_Selectable) ||
                    (typeof Window_Help !== "undefined" && w instanceof Window_Help);
                if (menu && w.visible && typeof w.refresh === "function") {
                    try { w.refresh(); } catch (e) { /* 個別視窗重畫失敗不影響遊戲 */ }
                }
            }
        };
    }

    window.MTT = { translate: translate, save: save, map: map, pending: pending };  // 除錯用（F8 主控台）
})();
