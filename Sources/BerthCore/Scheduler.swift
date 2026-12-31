public enum Lane: String, Codable, CaseIterable, Sendable {
    case build, test, sim

    /// Picks a lane from the command line being queued.
    public static func infer(_ command: [String]) -> Lane {
        let testWords: Set<String> = ["test", "test-without-building", "scan"]
        return command.contains(where: testWords.contains) ? .test : .build
    }
}

public struct Ticket: Codable, Equatable, Sendable {
    public var id: Int
    public var pid: Int32
    public var lane: Lane
    public var label: String
    public var directory: String
    /// Devices that would satisfy `--sim`; empty when no simulator is needed.
    public var candidates: [String]
    /// The leased simulator, set on admission.
    public var udid: String?
    public var running: Bool

    public init(
        id: Int, pid: Int32, lane: Lane, label: String, directory: String,
        candidates: [String] = [], udid: String? = nil, running: Bool = false
    ) {
        self.id = id
        self.pid = pid
        self.lane = lane
        self.label = label
        self.directory = directory
        self.candidates = candidates
        self.udid = udid
        self.running = running
    }
}

public struct Limits: Codable, Equatable, Sendable {
    public var build = 1
    public var test = 1
    /// Simulators that may be leased at the same time, across all lanes.
    public var sim = 2

    public init(build: Int = 1, test: Int = 1, sim: Int = 2) {
        self.build = build
        self.test = test
        self.sim = sim
    }

    public subscript(lane: Lane) -> Int {
        get {
            switch lane {
            case .build: build
            case .test: test
            case .sim: sim
            }
        }
        set {
            switch lane {
            case .build: build = newValue
            case .test: test = newValue
            case .sim: sim = newValue
            }
        }
    }
}

public enum Scheduler {
    /// Decides whether ticket `id` may start now.
    ///
    /// Waiting tickets are considered oldest first. Each one that fits reserves its
    /// resources, so a newer job never overtakes it; one that is blocked (for example
    /// on a busy simulator) does not hold back jobs that need something else.
    public static func admit(id: Int, tickets: [Ticket], limits: Limits) -> Ticket? {
        var lanes: [Lane: Int] = [:]
        var leased: Set<String> = []
        for ticket in tickets where ticket.running {
            lanes[ticket.lane, default: 0] += 1
            if let udid = ticket.udid { leased.insert(udid) }
        }

        for var ticket in tickets.sorted(by: { $0.id < $1.id }) where !ticket.running {
            var fits = lanes[ticket.lane, default: 0] < limits[ticket.lane]
            if fits, !ticket.candidates.isEmpty {
                ticket.udid = ticket.candidates.first { !leased.contains($0) }
                // A `sim` lane job is already counted by the lane limit above.
                fits = ticket.udid != nil && leased.count < limits.sim
            }
            if fits {
                lanes[ticket.lane, default: 0] += 1
                if let udid = ticket.udid { leased.insert(udid) }
            }
            if ticket.id == id {
                guard fits else { return nil }
                ticket.running = true
                return ticket
            }
        }
        return nil
    }
}
