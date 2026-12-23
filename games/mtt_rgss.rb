# 遊戲翻譯中心：文字顯示時換成譯文（RPG Maker VX Ace）。
# 安裝時插在 Main 前面；MTT_DATA（{原文 => 譯文} 的 Marshal，zlib 壓縮後 base64）由安裝程式加在這段最前面。
module MTT
  MAP = (Marshal.load(Zlib::Inflate.inflate(MTT_DATA.unpack("m")[0])) rescue Hash.new)

  def self.t(text)
    return text unless text.is_a?(String) && text.size >= 2
    hit = MAP[text]
    return hit if hit
    return text unless text.include?("\n")
    text.split("\n", -1).map { |l| s = l.strip; (h = MAP[s]) ? l.sub(s) { h } : l }.join("\n")
  end

  def self.fix(obj, *keys)
    keys.each do |k|
      next unless obj.instance_variable_defined?("@#{k}")
      v = obj.instance_variable_get("@#{k}")
      obj.instance_variable_set("@#{k}", t(v)) if v.is_a?(String)
    end
  end

  def self.fix_list(list)
    list.map! { |x| t(x) } if list.is_a?(Array)
  end
end

# 戰鬥訊息之類的固定字串
module Vocab
  constants.each do |c|
    v = const_get(c)
    next unless v.is_a?(String) && (h = MTT::MAP[v])
    remove_const(c)
    const_set(c, h)
  end
end

# 資料庫的名稱、說明、狀態訊息：載入後整批換掉，組合出來的句子（「%s 中毒了」）也跟著是中文
module DataManager
  class << self
    alias mtt_load_database load_database
    def load_database
      mtt_load_database
      [$data_actors, $data_classes, $data_skills, $data_items, $data_weapons,
       $data_armors, $data_enemies, $data_states].each do |list|
        (list || []).each do |o|
          MTT.fix(o, :name, :nickname, :description, :message1, :message2, :message3, :message4) if o
        end
      end
      s = $data_system
      return unless s
      MTT.fix(s, :currency_unit)
      [s.elements, s.skill_types, s.weapon_types, s.armor_types].each { |a| MTT.fix_list(a) }
      [s.terms.basic, s.terms.params, s.terms.etypes, s.terms.commands].each { |a| MTT.fix_list(a) } if s.terms
    end
  end
end

class Game_Actor
  alias mtt_name name
  def name; MTT.t(mtt_name); end         # 舊存檔裡存的是日文名字
  alias mtt_nickname nickname
  def nickname; MTT.t(mtt_nickname); end
end

class Game_Map
  alias mtt_display_name display_name
  def display_name; MTT.t(mtt_display_name); end
end

# 對話、說明欄：控制碼展開之前先換成譯文
class Window_Base
  alias mtt_convert_escape_characters convert_escape_characters
  def convert_escape_characters(text)
    mtt_convert_escape_characters(MTT.t(text.to_s))
  end
end

# 遊戲字型沒有的字（MTT_MISSING）改用 FALLBACK 畫，其餘維持原字型、原字級
module MTT
  FALLBACK = ["Microsoft JhengHei UI", "Microsoft YaHei", "MS Gothic"]
  MISSING = MTT_MISSING.empty? ? nil : Regexp.new("[#{MTT_MISSING}]")
  RUNS = MISSING && Regexp.new("[#{MTT_MISSING}]+|[^#{MTT_MISSING}]+")
end

# 其他直接畫在畫面上的字（選單、名稱）
class Bitmap
  alias mtt_draw_text draw_text
  def draw_text(*args)
    i = args[0].is_a?(Rect) ? 1 : 4
    args[i] = MTT.t(args[i]) if args[i].is_a?(String)
    text = args[i]
    return mtt_draw_text(*args) unless MTT::MISSING && text.is_a?(String) && text =~ MTT::MISSING
    r = i == 1 ? args[0] : Rect.new(*args[0, 4])
    align = args[i + 1] || 0
    runs = text.scan(MTT::RUNS)
    widths = runs.map { |s| mtt_font(s) { text_size(s).width } }
    total = widths.inject(0) { |a, b| a + b }
    return mtt_font(text) { mtt_draw_text(*args) } if total > r.width   # 塞不下：整句交給原本的壓縮處理
    x = r.x + (align == 1 ? (r.width - total) / 2 : align == 2 ? r.width - total : 0)
    runs.each_with_index do |s, k|
      mtt_font(s) { mtt_draw_text(x, r.y, widths[k] + 2, r.height, s) }
      x += widths[k]
    end
  end

  def mtt_font(text)
    return yield unless text =~ MTT::MISSING
    name = font.name
    font.name = MTT::FALLBACK
    begin
      yield
    ensure
      font.name = name
    end
  end
end
