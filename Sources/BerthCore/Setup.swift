import Foundation

/// Writes the Claude Code integration into a project. Safe to run more than once.
public enum Setup {
    static let hookCommand = "berth hook pre-tool-use"
    static let begin = "<!-- berth:begin -->"
    static let end = "<!-- berth:end -->"

    public static let instructions = """
        \(begin)
        ## Builds, tests and simulators

        This Mac is shared by parallel sessions. Queue heavy work with berth:

        - `berth run -- swift build`
        - `berth run --sim "iPhone 17" -- xcodebuild test -scheme App -destination 'id={udid}'`
        - `berth status` shows what is running and waiting.

        `{udid}` is replaced by the simulator leased to the job. Queued commands may
        wait longer than the Bash timeout: run them with `run_in_background`.
        \(end)
        """

    /// Adds the hook to the contents of a `settings.json`, keeping everything else.
    public static func settings(merging existing: Data?) throws -> Data {
        var root: [String: Any] = [:]
        if let existing, !existing.isEmpty {
            guard let object = try JSONSerialization.jsonObject(with: existing) as? [String: Any]
            else { throw BerthError("settings.json is not a JSON object") }
            root = object
        }
        guard var hooks = (root["hooks"] ?? [String: Any]()) as? [String: Any],
            var matchers = (hooks["PreToolUse"] ?? [[String: Any]]()) as? [[String: Any]]
        else { throw BerthError("settings.json has an unexpected `hooks` shape") }

        let installed = matchers.contains { matcher in
            (matcher["hooks"] as? [[String: Any]])?
                .contains { $0["command"] as? String == hookCommand } ?? false
        }
        if !installed {
            matchers.append([
                "matcher": "Bash",
                "hooks": [["type": "command", "command": hookCommand]],
            ])
        }
        hooks["PreToolUse"] = matchers
        root["hooks"] = hooks
        return try JSONSerialization.data(
            withJSONObject: root, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
    }

    /// Adds or refreshes the berth block in a `CLAUDE.md`.
    public static func memory(merging existing: String) -> String {
        if let start = existing.range(of: begin),
            let stop = existing.range(of: end, range: start.upperBound..<existing.endIndex)
        {
            return existing.replacingCharacters(
                in: start.lowerBound..<stop.upperBound, with: instructions)
        }
        if existing.isEmpty { return instructions + "\n" }
        return existing + (existing.hasSuffix("\n") ? "\n" : "\n\n") + instructions + "\n"
    }

    /// Installs into `project` and returns the files written.
    public static func install(in project: URL) throws -> [String] {
        let claude = project.appendingPathComponent(".claude")
        let settingsFile = claude.appendingPathComponent("settings.json")
        let memoryFile = project.appendingPathComponent("CLAUDE.md")

        // Read and merge both before writing either.
        let settings = try settings(merging: read(settingsFile))
        let memory = memory(
            merging: try read(memoryFile).map { String(decoding: $0, as: UTF8.self) } ?? "")

        try FileManager.default.createDirectory(at: claude, withIntermediateDirectories: true)
        try settings.write(to: settingsFile)
        try Data(memory.utf8).write(to: memoryFile)
        return [settingsFile.path, memoryFile.path]
    }

    // A missing file is fine; an unreadable one must not be overwritten.
    private static func read(_ url: URL) throws -> Data? {
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try Data(contentsOf: url)
    }
}
