# 遊戲翻譯中心：Godot 4 執行期翻譯（override.cfg 的 autoload 載入）。
# - 平常：把遊戲自己的日文翻譯檔收進來，先查出日文原句，再換成 mtt_translation.json 裡的中文。
# - 有環境變數 MTT_DUMP 時：把遊戲所有日文句子（翻譯檔、場景、資源、腳本裡的字串）寫進 mtt_dump.json
#   後關掉遊戲（安裝時用來取得原文）。
# - 程式當場組的句子（"残り%d回" % n、前半＋數字＋後半）用格式字串或分段查譯文。
# - 沒翻到的日文句子記在 mtt_seen.json，下次安裝會一起翻。
extends Node

const JP := "[\\x{3040}-\\x{30ff}]"


class MttTranslation:
	extends Translation
	var map := {}
	var inner: Array[Translation] = []
	var memo := {}
	var seen := {}
	var jp := RegEx.create_from_string(JP)
	var cjk := RegEx.create_from_string("[\\x{3040}-\\x{30ff}\\x{4e00}-\\x{9fff}]")
	var spec := RegEx.create_from_string("%[-+0-9.]*[a-zA-Z%]|\\{[^{}]*\\}")
	var glue := RegEx.create_from_string("[^0-9０-９.,:：/／%％+＋\\-×()（）\\[\\]【】「」『』\\s]+")
	var digit := RegEx.create_from_string("[0-9]")
	var forms := []

	func setup(m: Dictionary) -> void:
		map = m
		for k in m:
			var specs := _specs(k)
			if specs.is_empty() or specs != _specs(m[k]):
				continue                # 譯文的格式符號對不上：不用，免得數字跑錯位置
			var pat := "^"
			var at := 0
			for s in spec.search_all(k):
				pat += _escape(k.substr(at, s.get_start() - at)) + ("%" if s.get_string() == "%%" else "([\\s\\S]*?)")
				at = s.get_end()
			var re := RegEx.create_from_string(pat + _escape(k.substr(at)) + "$")
			if re.is_valid():
				forms.append([k.length(), re, m[k]])
		forms.sort_custom(func(a, b): return a[0] > b[0])

	func _specs(s: String) -> Array:
		return spec.search_all(s).map(func(m): return m.get_string())

	func _escape(s: String) -> String:
		var out := ""
		for c in s:
			out += "\\" + c if c in "\\.+*?()[]{}|^$" else c
		return out

	func _formatted(s: String):
		for f in forms:
			var m: RegExMatch = f[1].search(s)
			if m == null:
				continue
			var out := ""
			var at := 0
			var i := 1
			for p in spec.search_all(f[2]):
				out += f[2].substr(at, p.get_start() - at)
				if p.get_string() == "%%":
					out += "%"
				else:
					out += map.get(m.get_string(i), m.get_string(i))
					i += 1
				at = p.get_end()
			return out + f[2].substr(at)
		var out := ""
		var at := 0
		for p in glue.search_all(s):
			var h = map.get(p.get_string())
			if h == null and jp.search(p.get_string()) != null:
				return null
			out += s.substr(at, p.get_start() - at) + (h if h != null else p.get_string())
			at = p.get_end()
		out += s.substr(at)
		return out if out != s else null

	func _original(src: StringName, context: StringName) -> String:
		for t in inner:
			var m := t.get_message(src, context)
			if m != StringName():
				return String(m)
		return String(src)

	func _lookup(s: String):
		var hit = map.get(s)
		if hit != null or not "\n" in s:
			return hit
		var out := PackedStringArray()
		var any := false
		for line in s.split("\n"):
			var h = map.get(line.strip_edges())
			any = any or h != null
			out.append(line.replace(line.strip_edges(), h) if h != null else line)
		return "\n".join(out) if any else null

	func _get_message(src: StringName, context: StringName) -> StringName:
		var key := String(context) + "\u0001" + String(src)
		if memo.has(key):
			return memo[key]
		var s := _original(src, context)
		var hit = _lookup(s)
		if hit == null and cjk.search(s) != null:
			hit = _formatted(s)
			if hit == null and jp.search(s) != null and seen.size() < 5000:
				seen[s] = true
		var out := StringName(hit if hit != null else s)
		if hit == null and s == String(src):
			out = StringName()          # 沒有翻譯：交回給引擎，照原文顯示
		if digit.search(s) == null:     # 有數字的句子會一直變，記下來只是吃記憶體
			memo[key] = out
		return out


var dir := ""
var mtt: MttTranslation


func _enter_tree() -> void:
	dir = get_script().resource_path.get_base_dir()
	var games: Array[Translation] = []
	for p in ProjectSettings.get_setting("internationalization/locale/translations", PackedStringArray()):
		var t = load(p)
		if t is Translation and String(t.locale).begins_with("ja"):
			games.append(t)
	if OS.has_environment("MTT_DUMP"):
		_dump(games)
		return
	mtt = MttTranslation.new()
	mtt.locale = TranslationServer.get_locale()
	mtt.inner = games
	var data = _json("mtt_translation.json")
	if data is Dictionary:
		mtt.setup(data)
	var old = _json("mtt_seen.json")
	if old is Array:
		for s in old:
			mtt.seen[s] = true
	for t in games:
		TranslationServer.remove_translation(t)
	TranslationServer.add_translation(mtt)
	var timer := Timer.new()
	timer.wait_time = 30.0
	timer.autostart = true
	timer.timeout.connect(_save_seen)
	add_child(timer)


func _json(name: String):
	var path := dir.path_join(name)
	return JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST or what == NOTIFICATION_PREDELETE:
		_save_seen()


func _save_seen() -> void:
	if mtt == null or mtt.seen.is_empty():
		return
	var f := FileAccess.open(dir.path_join("mtt_seen.json"), FileAccess.WRITE)
	if f:
		f.store_string(JSON.stringify(mtt.seen.keys()))


# 一般翻譯檔有原句清單；壓縮過的（OptimizedTranslation）只剩雜湊，從內部表格讀出沒壓縮的字串
func _dump(games: Array[Translation]) -> void:
	var out := {}
	for t in games:
		if t is OptimizedTranslation:
			var ht: PackedInt32Array = t.get("hash_table")
			var bt: PackedInt32Array = t.get("bucket_table")
			var st: PackedByteArray = t.get("strings")
			for h in ht:
				if h == -1:
					continue
				for j in range(bt[h]):
					var b := h + 2 + j * 4
					if bt[b + 2] == bt[b + 3]:
						out[st.slice(bt[b + 1], bt[b + 1] + bt[b + 2]).get_string_from_utf8()] = true
		else:
			for k in t.get_message_list():
				out[String(t.get_message(k))] = true
	_walk("res://", out)
	var f := FileAccess.open(dir.path_join("mtt_dump.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify(out.keys()))
	f.close()
	get_tree().quit()


# 沒用翻譯檔的遊戲：文字直接寫在場景、資源和腳本裡
var visited := {}


func _walk(path: String, out: Dictionary) -> void:
	for d in DirAccess.get_directories_at(path):
		if d != ".godot":
			_walk(path.path_join(d), out)
	for f in DirAccess.get_files_at(path):
		var p := path.path_join(f.trim_suffix(".remap"))
		if f.get_extension() == "gdc":
			_script_strings(p, out)
		elif p.get_extension() in ["tscn", "scn", "tres", "res"]:
			_collect(ResourceLoader.load(p), out, 0)


func _collect(v, out: Dictionary, depth: int) -> void:
	if v is String or v is StringName:
		if _has_text(String(v)):
			out[String(v)] = true
	elif depth > 8:
		return
	elif v is Array or v is PackedStringArray:
		for x in v:
			_collect(x, out, depth + 1)
	elif v is Dictionary:
		for k in v:
			_collect(k, out, depth + 1)
			_collect(v[k], out, depth + 1)
	elif v is PackedScene:
		var state: SceneState = v.get_state()
		for i in state.get_node_count():
			for j in state.get_node_property_count(i):
				_collect(state.get_node_property_value(i, j), out, depth + 1)
	elif v is Resource and not (v is Script or v is Texture or v is AudioStream or v is Font or v is Mesh or v is Translation):
		if visited.has(v.get_instance_id()):
			return
		visited[v.get_instance_id()] = v
		for p in v.get_property_list():
			if p.usage & PROPERTY_USAGE_STORAGE:
				_collect(v.get(p.name), out, depth + 1)


func _has_text(s: String) -> bool:
	for c in s:
		var u := c.unicode_at(0)
		if u >= 0x3040 and u <= 0x30ff or u >= 0x4e00 and u <= 0x9fff:
			return true
	return false


# 編譯過的腳本：檔頭 12 位元組（GDSC、版本、解壓後大小），後面是 zstd；字串常數是「型別 4、長度、UTF-8」
func _script_strings(path: String, out: Dictionary) -> void:
	var b := FileAccess.get_file_as_bytes(path)
	if b.size() < 16 or b.slice(0, 4).get_string_from_ascii() != "GDSC":
		return
	var size := b.decode_u32(8)
	b = b.slice(12) if size == 0 else b.slice(12).decompress(size, FileAccess.COMPRESSION_ZSTD)
	for i in range(0, b.size() - 8, 4):
		if b.decode_u32(i) != TYPE_STRING:
			continue
		var n := b.decode_u32(i + 4)
		if n >= 2 and n <= 8000 and i + 8 + n <= b.size():
			var s := b.slice(i + 8, i + 8 + n).get_string_from_utf8()
			if _has_text(s):
				out[s] = true
