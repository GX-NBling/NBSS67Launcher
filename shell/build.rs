fn main() {
    println!("cargo:rerun-if-changed=assets/icon.ico");
    println!("cargo:rerun-if-changed=assets/icon.rgba");
    println!("cargo:rerun-if-changed=assets/ui.html");
    println!("cargo:rerun-if-changed=assets/payload.zip");
    println!("cargo:rerun-if-changed=assets/payload_hash.txt");

    #[cfg(windows)]
    {
        let mut res = winres::WindowsResource::new();
        res.set_icon("assets/icon.ico");
        res.set("FileDescription", "NBSS67 Launcher");
        res.set("ProductName", "NBSS67 Launcher");
        res.set("InternalName", "NBSS67Launcher");
        res.set("OriginalFilename", "NBSS67 Launcher.exe");
        res.set("LegalCopyright", "Minecraft is a trademark of Mojang Studios. This project is not affiliated with Mojang or Microsoft.");
        res.set_manifest(
            r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="NBSS67.Launcher" version="0.1.1.0" processorArchitecture="*"/>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
      <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
      <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
    </windowsSettings>
  </application>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
    </application>
  </compatibility>
</assembly>"#,
        );
        if let Err(exc) = res.compile() {
            panic!("failed to embed Windows resources: {exc}");
        }
    }
}
