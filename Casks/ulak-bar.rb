cask "ulak-bar" do
  version "0.2.0"
  sha256 "5a64af0f9ed0643f8dfd214e2082ba12d9aaf2f5253b7befe360d73dc7b2e7ca"

  url "https://github.com/usanli/ulak-bar/releases/download/v#{version}/Ulak-Bar.zip"
  name "Ulak Bar"
  desc "Lets a web chat such as Copilot work on a local folder"
  homepage "https://github.com/usanli/ulak-bar"

  depends_on formula: "python@3.13"
  depends_on macos: :sonoma

  app "Ulak Bar.app"

  uninstall quit: "app.ulak.bar"

  zap trash: "~/Library/Preferences/app.ulak.bar.plist"

  caveats <<~EOS
    Ulak Bar is not notarized by Apple, so macOS blocks its first launch.
    Try to open it once, then choose "Open Anyway" in
    System Settings > Privacy & Security.
  EOS
end
