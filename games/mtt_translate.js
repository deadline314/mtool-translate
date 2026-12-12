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
    function findLine(line) { return KANA.test(line) ? lookupParts(line, 0) : lookupLine(line); }
    function lookupParts(text, level) {
        var hit = lookupLine(text);
        if (hit !== undefined || !KANA.test(text) || outputs[text]) return hit === undefined ? text : hit;
        if (level === SEPARATORS.length) return undefined;
        var parts = text.split(SEPARATORS[level]);    // 奇數格是分隔的部分，照原樣留著
        for (var i = 0; i < parts.length; i += 2) {
            parts[i] = lookupParts(parts[i], level + 1);
            if (parts[i] === undefined) return undefined;
        }
        return parts.join("");
    }

    // 翻譯檔裡找得到就回傳譯文；整段沒有但每一行都有就逐行換；找不到回傳 undefined
    function lookup(text) {
        var hit = text.indexOf("\n") < 0 ? findLine(text) : lookupLine(text);
        if (hit !== undefined) return hit;
        if (outputs[text]) return text;
        if (text.indexOf("\n") >= 0) {
            var lines = text.split("\n");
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
        return text.split("\n").map(function (line) {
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
                offlineUntil = Date.now() + OFFLINE_RETRY;  // 翻譯中心沒開
                finish(null);
            });
        } catch (e) {
            finish(null);
        }
    }

    // 名牌控制碼 \\n<名字>、\\nc<名字>、\\nr<名字>：控制碼不送翻譯，裡面的名字在這裡換
    function nameTags(text) {
        return text.replace(/(\\n[cr]?<)([^<>]+)>/gi, function (whole, code, name) {
            var t = lookup(name);
            return t === undefined ? whole : code + t + ">";
        });
    }

    function translate(text) {
        if (typeof text !== "string" || text.length < 2 || !CJK.test(text)) return text;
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

    // 對話、說明、選項都會經過 convertEscapeCharacters；選單、名稱、道具走 drawText
    // 有的外掛先抓住原版函式再覆寫子類別（常見：Window_Message），只包 Window_Base 會被繞過，所以覆寫過的類別都包
    function wrapText(proto, key) {
        if (!Object.prototype.hasOwnProperty.call(proto, key)) return;
        var original = proto[key];
        proto[key] = function () {
            var args = Array.prototype.slice.call(arguments);
            args[0] = translate(args[0]);
            return original.apply(this, args);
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
    // 系統用語與訊息範本（「%1は%2の経験値を獲得！」）：要在填入數值前換
    if (typeof TextManager !== "undefined") {
        ["basic", "param", "command", "message"].forEach(function (key) {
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
    // 標題畫面與其他外掛直接畫在圖上的字：只查翻譯檔，不送翻譯
    if (typeof Bitmap !== "undefined" && Bitmap.prototype.drawText) {
        var bitmapDraw = Bitmap.prototype.drawText;
        Bitmap.prototype.drawText = function (text) {
            if (typeof text === "string" && text.length >= 2 && CJK.test(text)) {
                var t = lookup(text);
                if (t !== undefined) arguments[0] = t;
            }
            return bitmapDraw.apply(this, arguments);
        };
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
                if (since && Date.now() - since < MESSAGE_WAIT) waiting = true;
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
