/*:
 * @target MZ
 * @plugindesc 遊戲翻譯中心：文字顯示時換成譯文（由 MTool翻譯器 自動安裝）
 * @param server
 * @text 翻譯伺服器
 * @desc 遊戲翻譯中心的位址
 * @default http://127.0.0.1:6000/translate
 * @help
 * 譯文存在 index.html 旁邊的 mtt_translation.json（{"原文": "譯文"}），可直接編輯。
 * 翻譯檔沒有的句子送到遊戲翻譯中心翻譯，翻好存回翻譯檔，下次直接用。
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
                if (typeof loaded[k] === "string") map[k] = loaded[k];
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

    // 翻譯檔裡找得到就回傳譯文；整段沒有但每一行都有就逐行換；找不到回傳 undefined
    function lookup(text) {
        var hit = map[text];
        if (hit !== undefined) return hit;
        if (outputs[text]) return text;
        if (text.indexOf("\n") >= 0) {
            var lines = text.split("\n");
            for (var i = 0; i < lines.length; i++) {
                if (map[lines[i]] === undefined && CJK.test(lines[i])) return undefined;
            }
            return lines.map(function (l) { return map[l] !== undefined ? map[l] : l; }).join("\n");
        }
        return undefined;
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

    function translate(text) {
        if (typeof text !== "string" || text.length < 2 || !CJK.test(text)) return text;
        var t = lookup(text);
        if (t !== undefined) return t;
        request(text);  // 背景翻譯，這次先顯示原文
        return text;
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
    var convert = Window_Base.prototype.convertEscapeCharacters;
    Window_Base.prototype.convertEscapeCharacters = function (text) {
        return convert.call(this, translate(text));
    };
    var drawText = Window_Base.prototype.drawText;
    Window_Base.prototype.drawText = function (text, x, y, maxWidth, align) {
        return drawText.call(this, translate(text), x, y, maxWidth, align);
    };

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
