class Berth < Formula
  desc "Build, test and simulator queues for Claude Code"
  homepage "https://github.com/o-nnerb/berth"
  head "https://github.com/o-nnerb/berth.git", branch: "main"

  depends_on xcode: ["16.0", :build]
  depends_on macos: :ventura

  def install
    system "swift", "build", "--disable-sandbox", "--configuration", "release"
    bin.install ".build/release/berth"
  end

  test do
    ENV["BERTH_HOME"] = testpath/"state"
    assert_match "queue is empty", shell_output("#{bin}/berth status")
  end
end
