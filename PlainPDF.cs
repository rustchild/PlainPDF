// Starts app.pyw without a console window, passing along any PDF dropped or opened on it.
using System; using System.Diagnostics; using System.IO; using System.Windows.Forms;
static class P {
    [STAThread] static void Main(string[] a) {
        string dir = AppDomain.CurrentDomain.BaseDirectory, py = "PYTHONW";
        string own = Path.Combine(dir, "runtime\\pythonw.exe");      // the portable version
        if (File.Exists(own)) { py = own; dir = Path.Combine(dir, "app"); }
        if (!File.Exists(py)) py = "pythonw.exe";
        string args = "\"" + Path.Combine(dir, "app.pyw") + "\"";
        foreach (string s in a) {
            if (s == "--print") args += " --print";
            else { args += " \"" + Path.GetFullPath(s) + "\""; break; }
        }
        try { Process.Start(new ProcessStartInfo(py, args) { UseShellExecute = false }); }
        catch (Exception e) { MessageBox.Show("Couldn't start Python.\n\n" + e.Message, "Plain PDF"); }
    }
}
