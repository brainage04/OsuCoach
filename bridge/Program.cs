using System.Reflection;
using System.Runtime.Loader;
using System.Text.Json;
using Realms;
using osu.Game.Scoring;

var game = Environment.GetEnvironmentVariable("GAME") ?? throw new Exception("Set GAME to the lazer binary directory");
AssemblyLoadContext.Default.Resolving += (context, name) => {
    var dll = Path.Combine(game, name.Name + ".dll");
    return File.Exists(dll) ? context.LoadFromAssemblyPath(dll) : null;
};
Run(args);

static void Run(string[] args)
{
    var path = Path.GetFullPath(args[0]);
    if (Path.GetFileName(path) != "snapshot.realm" || !File.Exists(path))
        throw new Exception("Expected a Realm snapshot");
    using var snapshot = Realm.GetInstance(new RealmConfiguration(path) { IsDynamic = true, IsReadOnly = true });
    if (args.Length == 1) {
        Export(snapshot);
        return;
    }
    const BindingFlags flags = BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Public;
    var handle = typeof(Realm).GetField("SharedRealmHandle", flags).GetValue(snapshot);
    var version = (ulong)handle.GetType().GetMethod("GetSchemaVersion", flags).Invoke(handle, null);
    snapshot.Dispose();
    var hashes = JsonSerializer.Deserialize<string[]>(Console.In.ReadToEnd()) ?? [];
    if (hashes.Length == 0 || hashes.Distinct().Count() != hashes.Length) throw new Exception("Expected distinct practice maps");
    using var db = Realm.GetInstance(new RealmConfiguration(path) { IsDynamic = true, SchemaVersion = version });
    var missing = hashes.ToHashSet();
    foreach (dynamic b in db.DynamicApi.All("Beatmap"))
        if (b.Ruleset.ShortName == "osu" && !b.BeatmapSet.DeletePending && !b.Hidden) missing.Remove(b.MD5Hash);
    if (missing.Count != 0) throw new Exception("Practice maps are no longer installed");
    db.Write(() => {
        var entry = db.DynamicApi.All("BeatmapCollection").AsEnumerable().SingleOrDefault(c => c.DynamicApi.Get<string>("Name") == args[1]);
        var collection = (entry ?? db.DynamicApi.CreateObject("BeatmapCollection", Guid.NewGuid())).DynamicApi;
        collection.Set("Name", args[1]);
        collection.Set("LastModified", DateTimeOffset.UtcNow);
        var list = collection.GetList<string>("BeatmapMD5Hashes");
        list.Clear();
        foreach (var hash in hashes) list.Add(hash);
        if (!list.SequenceEqual(hashes)) throw new Exception("Collection readback failed");
    });
}

static void Export(Realm db)
{
    static void Row(object row) => Console.WriteLine(JsonSerializer.Serialize(row));
    foreach (dynamic b in db.DynamicApi.All("Beatmap")) {
        if (b.Ruleset.ShortName != "osu" || b.BeatmapSet.DeletePending || b.MD5Hash == null) continue;
        var m = b.Metadata;
        var d = b.Difficulty;
        Row(new { md5_hash = b.MD5Hash, beatmap_id = b.OnlineID, beatmapset_id = b.BeatmapSet.OnlineID,
            artist = m.Artist, title = m.Title, version = b.DifficultyName, creator = m.Author?.Username,
            sr_nomod = b.StarRating, bpm = b.BPM, cs = d.CircleSize, ar = d.ApproachRate, od = d.OverallDifficulty,
            length_s = b.Length / 1000, osu_file_hash = b.Hash, available = !b.Hidden, last_played = b.LastPlayed });
    }
    foreach (dynamic s in db.DynamicApi.All("Score")) {
        if (s.DeletePending || s.Ruleset.ShortName != "osu" || s.BeatmapInfo?.Ruleset.ShortName != "osu") continue;
        var files = ((IRealmObjectBase)s).DynamicApi.GetList<IRealmObjectBase>("Files");
        string replay = null;
        foreach (dynamic f in files) if (f.Filename.EndsWith(".osr", StringComparison.OrdinalIgnoreCase)) replay = f.File.Hash;
        Row(new { score_key = s.ID, md5_hash = s.BeatmapInfo.MD5Hash, user_id = s.User?.OnlineID,
            played_at = s.Date, rank = ((ScoreRank)(int)s.Rank).ToString(), passed = s.Rank != (int)ScoreRank.F,
            accuracy = s.Accuracy, max_combo = s.MaxCombo, total_score = s.TotalScore, mods_json = s.Mods,
            stats = s.Statistics, maximum = s.MaximumStatistics, replay_file_hash = replay, online_id = s.OnlineID,
            is_submitted = s.OnlineID > 0, legacy = s.IsLegacyScore });
    }
}
