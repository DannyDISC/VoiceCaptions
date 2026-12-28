// "Voice Captions.exe": runs run.py with the Python that is in the "python" folder.
//
// Python runs inside this program, not next to it, so Task Manager, the taskbar and
// XSOverlay all show "Voice Captions". Built by make_exe.py.

using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("Voice Captions")]
[assembly: AssemblyProduct("Voice Captions")]
[assembly: AssemblyDescription("Voice Captions")]
[assembly: AssemblyCopyright("Copyright (c) 2026 DannyDISC, MIT licence")]
[assembly: AssemblyVersion("0.0.0.0")]  // make_exe.py puts the real version here
[assembly: AssemblyFileVersion("0.0.0.0")]
[assembly: AssemblyInformationalVersion("VERSION")]

static class Launcher
{
    const uint AlteredSearchPath = 0x8;  // a DLL finds its own DLLs in its own folder

    [DllImport("kernel32.dll")]
    static extern uint SetErrorMode(uint mode);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr LoadLibraryExW(string path, IntPtr reserved, uint flags);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int MessageBoxW(IntPtr window, string text, string title, uint type);

    [DllImport("python314.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int Py_Main(
        int count, [MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] arguments);

    [STAThread]  // the window needs it for the clipboard
    static int Main(string[] given)
    {
        SetErrorMode(0x0001 | 0x0002);  // no error boxes of Windows itself: this program has clearer ones
        string exe = Assembly.GetExecutingAssembly().Location;
        string root = Path.GetDirectoryName(exe);

        // The DLLs are loaded here, because other parts ask for them by name only, and Windows
        // does not look in the "python" folder. Without the other files Python would end silently.
        foreach (string name in new[] {
            "vcruntime140.dll", "vcruntime140_1.dll", "python314.dll", "python3.dll", "python314.zip",
            "_ctypes.pyd", "libffi-8.dll", "_socket.pyd", "select.pyd", "..\\run.py", "..\\setup.py" })
        {
            string path = Path.GetFullPath(Path.Combine(root, "python", name));
            if (name.EndsWith(".dll")
                ? LoadLibraryExW(path, IntPtr.Zero, AlteredSearchPath) == IntPtr.Zero
                : !File.Exists(path))
            {
                MessageBoxW(IntPtr.Zero,
                    "Voice Captions cannot start, because this file is missing or damaged:\n\n" + path
                    + "\n\nKeep \"Voice Captions.exe\" in its own folder, together with the other files.",
                    "Voice Captions", 0x10);
                return 1;
            }
        }

        // To listen to one app, the program starts itself again as a helper: exe -I -c "...".
        string[] arguments = given.Length > 0 && given[0] == "-I"
            ? given
            : new[] { "-I", Path.Combine(root, "run.py") };
        string[] all = new string[arguments.Length + 1];
        all[0] = exe;
        arguments.CopyTo(all, 1);
        return Py_Main(all.Length, all);
    }
}
