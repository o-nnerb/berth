import Foundation

/// The Claude Code `PreToolUse` hook: sends heavy commands through the queue.
///
/// It only denies, and never rewrites or approves a command, so it cannot widen what
/// Claude Code's own permission rules allow. It is a guard rail, not a sandbox.
public enum Hook {
    /// Returns the JSON to print, or `nil` to let the command through.
    public static func response(to input: Data) -> Data? {
        struct Input: Decodable {
            struct ToolInput: Decodable { var command: String? }
            var tool_name: String?
            var tool_input: ToolInput?
        }
        guard let input = try? JSONDecoder().decode(Input.self, from: input),
            input.tool_name == "Bash",
            let command = input.tool_input?.command,
            let offender = unqueued(in: command)
        else { return nil }

        let reason = """
            `\(offender)` must go through the berth queue so parallel sessions do not \
            fight over this Mac. Run it as `berth run -- <command>`, adding \
            `--sim "<device name>"` when it needs a simulator (write {udid} where the \
            device id goes, e.g. -destination 'id={udid}'). Waiting in the queue can \
            outlast the Bash timeout, so use run_in_background.
            """
        let output: [String: Any] = [
            "hookSpecificOutput": [
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            ]
        ]
        return try? JSONSerialization.data(withJSONObject: output, options: [.sortedKeys])
    }

    /// The first heavy command in a shell line that is not wrapped in `berth`.
    public static func unqueued(in line: String) -> String? {
        for var words in segments(line) {
            var skip = false
            while let first = words.first {
                if first.hasPrefix("BERTH_SKIP=") { skip = true }
                let isAssignment = first.first != "-" && first.contains("=")
                guard isAssignment || ["env", "time", "nice", "nohup", "xcrun"].contains(first)
                else { break }
                words.removeFirst()
            }
            guard !skip, let first = words.first else { continue }
            let program = (first as NSString).lastPathComponent
            let rest = Array(words.dropFirst())
            if let match = heavy(program, rest) { return match }
        }
        return nil
    }

    private static func heavy(_ program: String, _ arguments: [String]) -> String? {
        switch program {
        case "xcodebuild":
            let queries: Set<String> = [
                "-list", "-version", "-showsdks", "-showBuildSettings", "-showdestinations",
                "-help", "-usage",
            ]
            return arguments.contains(where: queries.contains) ? nil : "xcodebuild"
        case "swift":
            guard let verb = arguments.first, verb == "build" || verb == "test" else { return nil }
            return "swift \(verb)"
        case "simctl":
            guard let verb = arguments.first, verb == "boot" else { return nil }
            return "simctl boot"
        default:
            return nil
        }
    }

    /// Splits a shell line into commands and words, keeping quoted text together.
    static func segments(_ line: String) -> [[String]] {
        var segments: [[String]] = []
        var words: [String] = []
        var word = ""
        var quote: Character?
        var escaped = false

        func endWord() {
            if !word.isEmpty { words.append(word) }
            word = ""
        }
        func endSegment() {
            endWord()
            if !words.isEmpty { segments.append(words) }
            words = []
        }

        for character in line {
            if escaped {
                if character != "\n" { word.append(character) }
                escaped = false
            } else if character == "\\", quote != "'" {
                escaped = true
            } else if let open = quote {
                if character == open { quote = nil } else { word.append(character) }
            } else if character == "\"" || character == "'" {
                quote = character
            } else if character == " " || character == "\t" {
                endWord()
            } else if ";|&\n()".contains(character) {
                endSegment()
            } else {
                word.append(character)
            }
        }
        endSegment()
        return segments
    }
}
