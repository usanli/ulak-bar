cask "ulak-bar" do
  version "0.8.0"
  sha256 "6db6773b1b3967526e82cbdc2d3a870c51ee4794c595bf60c2b4e9e17297b6ce"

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
