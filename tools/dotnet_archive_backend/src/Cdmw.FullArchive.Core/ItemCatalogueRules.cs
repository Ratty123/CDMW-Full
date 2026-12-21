using System.Text.Json;
using System.Text.RegularExpressions;

namespace Cdmw.FullArchive.Core;

// Shared with cdmw/core/item_index.py. Match specific item families and
// equipment references before broad inventory buckets and naming fallbacks.
internal static class ItemCatalogueRules
{
    private sealed record Rule(string Category, string Group, int[]? Ids, int[]? Types, bool? Housing,
        string? Name, string? Slot, string? Display)
    {
        private readonly Regex? _name = Pattern(Name);
        private readonly Regex? _slot = Pattern(Slot);
        private readonly Regex? _display = Pattern(Display);

        public bool Matches(ArchiveItemCatalogRecord item, string displayName) =>
            (Ids is null || Ids.Contains(item.GameCategory))
            && (Types is null || Types.Contains(item.ItemType))
            && (Housing is null || Housing == item.HousingOnly)
            && (_slot is null || _slot.IsMatch(item.EquipType))
            && (_name is null || _name.IsMatch(item.InternalName))
            && (_display is null || _display.IsMatch(displayName));
    }

    private sealed record HousingGroup(string Group, string Pattern)
    {
        public readonly Regex Matcher = ItemCatalogueRules.Pattern(Pattern)!;
    }

    private sealed record RuleSet(Rule[] Rules, HousingGroup[] HousingGroups);
    private static readonly RuleSet Definitions = Load();

    private static Regex? Pattern(string? value) => value is null ? null :
        new Regex(value, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.NonBacktracking);

    private static RuleSet Load()
    {
        using var stream = typeof(ItemCatalogueRules).Assembly.GetManifestResourceStream("item_catalogue_rules.json")
            ?? throw new InvalidDataException("Item catalogue rules are missing.");
        return JsonSerializer.Deserialize<RuleSet>(stream, JsonSerializerOptions.Web)
            ?? throw new InvalidDataException("Item catalogue rules are empty.");
    }

    public static (string Category, string Group)? Classify(ArchiveItemCatalogRecord item, string displayName)
    {
        foreach (var rule in Definitions.Rules)
        {
            if (!rule.Matches(item, displayName)) continue;
            if (rule.Group != "*") return (rule.Category, rule.Group);
            var text = item.GameCategory < 0 ? item.InternalName : $"{item.InternalName} {displayName}";
            var match = Definitions.HousingGroups.FirstOrDefault(group => group.Matcher.IsMatch(text));
            return (rule.Category, match?.Group ?? "Decor");
        }
        return null;
    }
}
