class Berth < Formula
  desc "Local queue for builds, tests and shared resources across parallel sessions on one machine"
  homepage "https://github.com/o-nnerb/berth"
  license "MIT"
  # The code comes from the tap itself: tapping already brings what will be installed.
  url "file://#{File.expand_path("..", __dir__)}", using: :git, branch: "main"
  version "1.1.1"

  on_macos do
    depends_on xcode: ["26.0", :build]
    depends_on macos: :tahoe
  end

  # macOS has both already; on Linux brew provides them
  uses_from_macos "perl"
  uses_from_macos "python"

  def install
    libexec.install "bin", "lib", "share"
    bin.install_symlink libexec/"bin/berth"
  end

  def caveats
    <<~TEXT
      Prepare the devices and the configuration (nothing is deleted):
        berth setup --dry-run     # shows what it would do
        berth setup --create      # creates simulators just for the queue

      For Claude Code, inside a project:
        berth init
    TEXT
  end

  test do
    ENV["BERTH_STATE"] = testpath/"state"
    ENV["BERTH_CONFIG"] = testpath/"conf"
    ENV["BERTH_WATCHDOG"] = "0"
    ENV["BERTH_CODE"] = testpath/"code"
    assert_match version.to_s, shell_output("#{bin}/berth version")
    assert_match "build: free", shell_output("#{bin}/berth status")
    system bin/"berth", "build", "--", "true"
  end
end
