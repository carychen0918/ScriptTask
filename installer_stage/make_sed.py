from pathlib import Path

text = r"""[Version]
Class=IEXPRESS
SEDVersion=3
[Options]
PackagePurpose=InstallApp
ShowInstallProgramWindow=1
HideExtractAnimation=0
UseLongFileName=1
InsideCompressed=1
CAB_FixedSize=0
CAB_ResvCodeSigning=0
RebootMode=N
InstallPrompt=%InstallPrompt%
DisplayLicense=%DisplayLicense%
FinishMessage=%FinishMessage%
TargetName=%TargetName%
FriendlyName=%FriendlyName%
AppLaunched=%AppLaunched%
PostInstallCmd=<None>
AdminQuietInstCmd=
UserQuietInstCmd=
SourceFiles=SourceFiles
[Strings]
InstallPrompt=是否安装 ScriptTask 桌面版？不需要授权码。
DisplayLicense=
FinishMessage=安装完成。桌面已生成 ScriptTask 图标，程序会自动打开。
TargetName=F:\ChenCode\ScriptTask\ScriptTask-Setup.exe
FriendlyName=ScriptTask
AppLaunched=cmd /c install.bat
FILE0="install.bat"
FILE1="ScriptTask.zip"
FILE2="readme.txt"
[SourceFiles]
SourceFiles0=F:\ChenCode\ScriptTask\installer_stage
[SourceFiles0]
%FILE0%=
%FILE1%=
%FILE2%=
"""
path = Path(__file__).with_name("setup.sed")
path.write_text(text, encoding="mbcs")
print(path)
