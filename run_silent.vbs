' Launch FreeCodeMonkey without any console window.
'
' Double-click this file instead of run.bat. It starts main.py with the venv's
' pythonw.exe (windowed interpreter) through WScript.Shell, so no black command
' box appears at all -- not even for a split second.
'
' Symmetric to run.bat: run.bat is the debugging launcher (keeps the console
' visible so tracebacks stay on screen), this is the everyday launcher.

Option Explicit

Dim fso, shell
Dim baseDir, mainPy, pythonExe, pythonwExe, rc

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = baseDir

mainPy = baseDir & "\main.py"
pythonExe = baseDir & "\.venv\Scripts\python.exe"
pythonwExe = baseDir & "\.venv\Scripts\pythonw.exe"

If Not fso.FileExists(mainPy) Then
    MsgBox "main.py not found in:" & vbCrLf & baseDir, vbCritical, "FreeCodeMonkey"
    WScript.Quit 1
End If

If Not fso.FileExists(pythonwExe) Then
    If fso.FileExists(pythonExe) Then
        ' venv without pythonw.exe: still start, but a console will show up.
        shell.Run """" & pythonExe & """ """ & mainPy & """", 1, False
        WScript.Quit 0
    End If
    MsgBox "Virtual environment not found:" & vbCrLf & pythonExe & vbCrLf & vbCrLf & _
           "Create it first:" & vbCrLf & _
           "  python -m venv .venv" & vbCrLf & _
           "  .venv\Scripts\python.exe -m pip install -r requirements.txt", _
           vbCritical, "FreeCodeMonkey"
    WScript.Quit 1
End If

' A venv can exist yet be broken (its base Python was moved or removed). Probe it
' hidden and fast, otherwise pythonw would fail silently with no window to see.
rc = shell.Run("""" & pythonExe & """ -c ""import sys""", 0, True)
If rc <> 0 Then
    MsgBox "The virtual environment is broken: python.exe cannot run." & vbCrLf & vbCrLf & _
           "Repair it in place (installed packages are kept):" & vbCrLf & _
           "  py -3.13 -m venv --upgrade .venv" & vbCrLf & vbCrLf & _
           "Or recreate it:" & vbCrLf & _
           "  python -m venv --clear .venv" & vbCrLf & _
           "  .venv\Scripts\python.exe -m pip install -r requirements.txt", _
           vbCritical, "FreeCodeMonkey"
    WScript.Quit 1
End If

' 0 = hidden window, False = do not wait. Crash details land in
' .free-code-monkey\logs\app.log and in a dialog raised by the app itself.
shell.Run """" & pythonwExe & """ """ & mainPy & """", 0, False
WScript.Quit 0
