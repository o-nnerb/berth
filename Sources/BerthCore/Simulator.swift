import Foundation

public struct Device: Codable, Equatable, Sendable {
    public var udid: String
    public var name: String
    public var runtime: String
    public var state: String
}

public enum Simulator {
    public static func available() throws -> [Device] {
        try parse(capture(["simctl", "list", "devices", "available", "--json"]))
    }

    /// Parses `simctl list devices --json`, newest runtime first.
    public static func parse(_ data: Data) throws -> [Device] {
        struct Listing: Decodable {
            struct Entry: Decodable {
                var udid: String
                var name: String
                var state: String
            }
            var devices: [String: [Entry]]
        }
        let listing = try JSONDecoder().decode(Listing.self, from: data)
        return listing.devices
            .sorted { $0.key.compare($1.key, options: .numeric) == .orderedDescending }
            .flatMap { runtime, entries in
                let short = runtime.replacingOccurrences(
                    of: "com.apple.CoreSimulator.SimRuntime.", with: "")
                return entries.map {
                    Device(udid: $0.udid, name: $0.name, runtime: short, state: $0.state)
                }
            }
    }

    /// Devices matching a UDID or an exact name. A name matches only its newest runtime,
    /// so a job never silently runs on an older OS.
    public static func candidates(_ query: String, in devices: [Device]) -> [Device] {
        if let exact = devices.first(where: { $0.udid == query }) { return [exact] }
        let named = devices.filter { $0.name.caseInsensitiveCompare(query) == .orderedSame }
        guard let newest = named.first?.runtime else { return [] }
        return named.filter { $0.runtime == newest }
    }

    /// Boots the device if needed and waits until it is usable.
    public static func boot(_ udid: String) throws {
        _ = try capture(["simctl", "bootstatus", udid, "-b"])
    }

    public static func shutdown(_ udid: String) {
        _ = try? capture(["simctl", "shutdown", udid])
    }

    private static func capture(_ arguments: [String]) throws -> Data {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/xcrun")
        process.arguments = arguments
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.standardError
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw BerthError("xcrun \(arguments.joined(separator: " ")) failed")
        }
        return data
    }
}
