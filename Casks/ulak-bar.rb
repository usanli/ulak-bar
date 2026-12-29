cask "ulak-bar" do
  version "0.7.2"
  sha256 "e46f0a6429025c40eb15ddc59e0ac9e88bd290ef155d75d8e4c2a773d21deb86"

  url "https://github.com/usanli/ulak-bar/releases/download/v#{version}/Ulak-Bar.zip"
  name "Ulak Bar"
  desc "Lets a web chat such as Copilot work on a local folder"
  homepage "https://github.com/usanli/ulak-bar"

  auto_updates true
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
