// 缺字時用 Windows 內建的微軟正黑體補（Unity 6 的 TextMeshPro）。
// 為什麼不用 XUnity 的字型包：Unity 6 讀不了舊版字型包（文字整個消失），給 Unity 6 的那包只有簡體字。
// 安裝時用 Windows 內建的 csc 編譯（C# 5 語法）；TMPro 用反射找，Mono 與 IL2CPP 共用同一份。
using System;
using System.Reflection;
using BepInEx;
#if IL2CPP
using BepInEx.Unity.IL2CPP;
#endif

[BepInPlugin("mtt.font", "MTT Font", "1.0.0")]
#if IL2CPP
public class MttFont : BasePlugin
{
    public override void Load() { Run(delegate(string s) { Log.LogMessage(s); }); }
#else
public class MttFont : BaseUnityPlugin
{
    void Awake() { Run(delegate(string s) { Logger.LogMessage(s); }); }
#endif
    static readonly string[] Families = { "Microsoft JhengHei", "Microsoft YaHei", "Arial Unicode MS" };

    static void Run(Action<string> log)
    {
        try { log(AddFallback()); }
        catch (Exception e) { log("font failed: " + (e.InnerException ?? e)); }   // 補不了字型，遊戲照常跑
    }

    static string AddFallback()
    {
        Assembly tmp = Assembly.Load("Unity.TextMeshPro");
        MethodInfo create = tmp.GetType("TMPro.TMP_FontAsset", true)
            .GetMethod("CreateFontAsset", new Type[] { typeof(string), typeof(string), typeof(int) });
        PropertyInfo prop = tmp.GetType("TMPro.TMP_Settings", true).GetProperty("fallbackFontAssets");
        if (create == null || prop == null) return "font failed: TextMeshPro too old";
        foreach (string family in Families)
        {
            object font = create.Invoke(null, new object[] { family, "Regular", 90 });
            if (font == null) continue;
            object list = prop.GetValue(null, null);
            if (list == null)
            {
                list = Activator.CreateInstance(prop.PropertyType);
                prop.SetValue(null, list, null);
            }
            list.GetType().GetMethod("Add").Invoke(list, new object[] { font });
            return "font ok: " + family;
        }
        return "font failed: no system font";
    }
}
