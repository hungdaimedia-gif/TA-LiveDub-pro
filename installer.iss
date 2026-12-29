; Inno Setup: tạo file cài đặt HDS-Play-Setup-<phiên bản>.exe từ dist\HDS-Play.
; Chạy qua build.bat, không cần gọi tay.
#define AppVersion "3.1.0"

[Setup]
AppId={{B3F7A2D4-1C6E-4F9A-8E25-6D0C9B7A4E52}
AppName=HDS-Play
AppVersion={#AppVersion}
AppPublisher=HDS
DefaultDirName={localappdata}\Programs\HDS-Play
DefaultGroupName=HDS-Play
PrivilegesRequired=lowest
LicenseFile=installer-license.txt
OutputDir=Output
OutputBaseFilename=HDS-Play-Setup-{#AppVersion}
SetupIconFile=build\icon.ico
UninstallDisplayIcon={app}\HDS-Play.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng ngoài màn hình (Desktop)"; GroupDescription: "Biểu tượng:"
; Tải model / giọng đọc: cài xong app tự mở trang "Cài đặt model & giọng" và tải đúng các mục đã tích
; (cần mạng; mục nào máy đã có, kể cả dùng chung của TA-LiveSub, thì bỏ qua).
Name: "models"; Description: "Tải model dịch và giọng đọc Piper sau khi cài (cần mạng)"; GroupDescription: "Model và giọng đọc:"
Name: "models\gemma4B"; Description: "Gemma 3 4B — 2,4 GB, nhẹ nhất, hợp card 4–6 GB (nên chọn)"; Flags: exclusive
Name: "models\gemma4E4B"; Description: "Gemma 4 E4B — 5,2 GB, dịch hay nhất, cần card từ 8 GB"; Flags: exclusive unchecked
Name: "models\qwen35_4B"; Description: "Qwen3.5 4B — 3,0 GB, nhanh như Gemma 3 4B"; Flags: exclusive unchecked
Name: "vieneu"; Description: "Tải thêm giọng VieNeu (tự nhiên nhất, ~1,5 GB, tốn máy hơn)"; GroupDescription: "Model và giọng đọc:"; Flags: unchecked

[InstallDelete]
; Nâng cấp từ TA-LiveDub (trước 3.1): bỏ file chạy và lối tắt mang tên cũ.
Type: files; Name: "{app}\TA-LiveDub.exe"
Type: files; Name: "{group}\TA-LiveDub.lnk"
Type: files; Name: "{group}\Gỡ cài đặt TA-LiveDub.lnk"
Type: files; Name: "{autodesktop}\TA-LiveDub.lnk"

[Files]
Source: "dist\HDS-Play\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\HDS-Play"; Filename: "{app}\HDS-Play.exe"
Name: "{group}\Gỡ cài đặt HDS-Play"; Filename: "{uninstallexe}"
Name: "{autodesktop}\HDS-Play"; Filename: "{app}\HDS-Play.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\HDS-Play.exe"; Parameters: "{code:InstallArgs}"; Description: "{code:RunText}"; Flags: nowait postinstall skipifsilent

[Code]
// Các mục cần tải, truyền cho app: --install-models model-gemma4B,piper[,vieneu]
function InstallArgs(Param: String): String;
var Keys: String;
begin
  Keys := '';
  if WizardIsTaskSelected('models\gemma4B') then Keys := 'model-gemma4B,piper'
  else if WizardIsTaskSelected('models\gemma4E4B') then Keys := 'model-gemma4E4B,piper'
  else if WizardIsTaskSelected('models\qwen35_4B') then Keys := 'model-qwen35_4B,piper';
  if WizardIsTaskSelected('vieneu') then
  begin
    if Keys <> '' then Keys := Keys + ',';
    Keys := Keys + 'vieneu';
  end;
  if Keys = '' then Result := '' else Result := '--install-models ' + Keys;
end;

function RunText(Param: String): String;
begin
  if InstallArgs('') <> '' then Result := 'Mở HDS-Play và bắt đầu tải model / giọng đọc'
  else Result := 'Mở HDS-Play ngay';
end;

// Gỡ cài đặt chỉ xoá app. Thư mục model/giọng đọc (HDS-Play Data, hoặc thư mục dữ liệu của bản cũ) giữ nguyên để cài lại không phải tải lại;
// muốn xoá hẳn thì tự xoá thư mục đó.
