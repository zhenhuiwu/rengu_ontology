using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

internal sealed class Launcher : Form
{
    private readonly string root, runDirectory, logPath, readySignal, stopSignal;
    private readonly Label status = new Label { AutoSize = true, MaximumSize = new Size(460, 0) };
    private readonly Button start = new Button { Text = "启动服务", AutoSize = true };
    private readonly Button stop = new Button { Text = "停止服务", AutoSize = true };
    private readonly Button open = new Button { Text = "打开网页", AutoSize = true };
    private readonly Button edit = new Button { Text = "编辑配置", AutoSize = true };
    private readonly Button log = new Button { Text = "查看日志", AutoSize = true };
    private readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 250 };
    private readonly object logLock = new object();
    private StreamWriter output;
    private Process server;
    private DateTime? stopRequested;
    private string statePath, stopPath, browserUrl;
    private bool closing;

    private bool Headless { get { return readySignal != null; } }
    protected override bool ShowWithoutActivation { get { return Headless; } }

    private Launcher(string root, string installation, string readySignal, string stopSignal)
    {
        this.root = root;
        this.readySignal = readySignal;
        this.stopSignal = stopSignal;
        runDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RenguOntology", installation);
        logPath = Path.Combine(runDirectory, "launcher.log");
        Text = "仁谷本体平台";
        Font = new Font("Microsoft YaHei UI", 9F);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(496, 129);
        MinimumSize = new Size(500, 168);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Padding = new Padding(12);
        BackColor = Color.White;
        if (Headless) {
            ShowInTaskbar = false;
            Opacity = 0;
        }

        var controls = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Dock = DockStyle.Bottom };
        controls.Controls.AddRange(new Control[] { start, stop, open, edit, log });
        Controls.Add(controls);
        status.Dock = DockStyle.Top;
        Controls.Add(status);

        start.Click += delegate { StartService(); };
        stop.Click += delegate { StopService(); };
        open.Click += delegate { if (browserUrl != null) OpenExternal(browserUrl, null); };
        edit.Click += delegate { if (EnsureConfig()) OpenExternal(Notepad, Quote(Path.Combine(root, ".env"))); };
        log.Click += delegate { if (File.Exists(logPath)) OpenExternal(Notepad, Quote(logPath)); };
        timer.Tick += delegate { UpdateService(); };
        Shown += delegate { StartService(); };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (server == null) return;
            e.Cancel = true;
            closing = true;
            if (!stopRequested.HasValue) StopService();
        };
        SetButtons();
    }

    private bool EnsureConfig()
    {
        var path = Path.Combine(root, ".env");
        if (File.Exists(path)) return true;
        try {
            File.Copy(Path.Combine(root, ".env.example"), path);
            status.Text = "已创建配置。填写数据库连接后，点击启动服务。";
        } catch (IOException) {
            status.Text = "无法创建 .env。请检查配置模板和目录权限。";
        } catch (UnauthorizedAccessException) {
            status.Text = "无法写入配置目录。请将程序解压到可写目录。";
        }
        return File.Exists(path);
    }

    private void StartService()
    {
        if (server != null) return;
        var configured = File.Exists(Path.Combine(root, ".env"));
        if (Headless && !configured) {
            StartupFailed("请先填写 .env 配置。");
            return;
        }
        if (!EnsureConfig() || !configured) return;
        var python = Path.Combine(root, "runtime", "python.exe");
        var entry = Path.Combine(root, "start_windows.py");
        if (!File.Exists(python) || !File.Exists(entry)) {
            StartupFailed("程序文件不完整。请重新解压整个部署包。");
            return;
        }

        try {
            Directory.CreateDirectory(runDirectory);
            var id = Guid.NewGuid().ToString("N");
            statePath = Path.Combine(runDirectory, id + ".ready");
            stopPath = Path.Combine(runDirectory, id + ".stop");
            output = new StreamWriter(logPath, false, new UTF8Encoding(false)) { AutoFlush = true };
            var info = new ProcessStartInfo(python,
                "-I -B -u -X utf8 " + Quote(entry) + " --state-file " + Quote(statePath) + " --stop-file " + Quote(stopPath)) {
                WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = true, RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            server = Process.Start(info);
        } catch (Exception e) {
            WriteLog("启动器: " + e.GetType().Name);
            CloseLog();
            StartupFailed("启动失败，请检查程序路径和日志。");
            return;
        }
        server.OutputDataReceived += delegate(object sender, DataReceivedEventArgs args) { WriteLog(args.Data); };
        server.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs args) { WriteLog(args.Data); };
        server.BeginOutputReadLine();
        server.BeginErrorReadLine();
        status.Text = "正在启动，等待服务就绪。";
        timer.Start();
        SetButtons();
    }

    private void StartupFailed(string message)
    {
        status.Text = message;
        SetButtons();
        if (!Headless) return;
        Console.Error.WriteLine(message);
        Environment.ExitCode = 1;
        Close();
    }

    private void StopService()
    {
        if (server == null || server.HasExited) return;
        if (stopRequested.HasValue) {
            if (MessageBox.Show(this, "后台进程还未停止。是否终止本次启动的进程？",
                Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes) {
                try { server.Kill(); }
                catch (InvalidOperationException) { }
                catch (System.ComponentModel.Win32Exception) { status.Text = "无法终止后台进程。"; }
            }
            return;
        }
        try { File.WriteAllText(stopPath, "stop"); }
        catch (IOException) { status.Text = "无法发送停止信号。"; return; }
        catch (UnauthorizedAccessException) { status.Text = "无法发送停止信号。"; return; }
        stopRequested = DateTime.UtcNow;
        status.Text = "正在停止服务。";
        SetButtons();
    }

    private void UpdateService()
    {
        if (server.HasExited) {
            var exit = server.ExitCode;
            timer.Stop();
            server.Dispose();
            server = null;
            CloseLog();
            DeleteMarker(statePath);
            DeleteMarker(stopPath);
            browserUrl = null;
            status.Text = stopRequested.HasValue || exit == 0 ? "服务已停止。" : "启动或运行失败。请查看日志。";
            if (Headless && (!stopRequested.HasValue || exit != 0)) Environment.ExitCode = exit == 0 ? 1 : exit;
            stopRequested = null;
            SetButtons();
            if (closing || Headless) Close();
            return;
        }
        if (Headless && !stopRequested.HasValue && File.Exists(stopSignal)) StopService();
        if (stopRequested.HasValue) {
            if (!Headless && !stop.Enabled && (DateTime.UtcNow - stopRequested.Value).TotalSeconds >= 25) {
                status.Text = "服务仍在停止。";
                stop.Text = "终止进程";
                stop.Enabled = true;
            }
            return;
        }
        if (browserUrl != null || !File.Exists(statePath)) return;
        Uri uri;
        try {
            if (!Uri.TryCreate(File.ReadAllText(statePath, Encoding.UTF8).Trim(), UriKind.Absolute, out uri)
                || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps) || uri.UserInfo.Length != 0) return;
        } catch (IOException) { return; }
        browserUrl = uri.AbsoluteUri;
        status.Text = "服务已就绪\n" + browserUrl;
        SetButtons();
        if (!Headless) {
            OpenExternal(browserUrl, null);
            return;
        }
        var temporary = Path.Combine(Path.GetDirectoryName(readySignal), Guid.NewGuid().ToString("N") + ".tmp");
        try {
            File.WriteAllText(temporary, browserUrl);
            File.Move(temporary, readySignal);
        } catch (Exception e) {
            if (!(e is IOException || e is UnauthorizedAccessException)) throw;
            WriteLog("就绪标记写入失败: " + e.GetType().Name);
            Environment.ExitCode = 1;
            StopService();
        } finally {
            DeleteMarker(temporary);
        }
    }

    private void SetButtons()
    {
        start.Enabled = server == null;
        stop.Text = "停止服务";
        stop.Enabled = server != null && !stopRequested.HasValue;
        open.Enabled = browserUrl != null && !stopRequested.HasValue;
        log.Enabled = File.Exists(logPath);
    }

    private static string Quote(string path) { return "\"" + path + "\""; }
    private static readonly string Notepad = Path.Combine(Environment.SystemDirectory, "notepad.exe");

    private void OpenExternal(string target, string arguments)
    {
        try { Process.Start(new ProcessStartInfo(target, arguments ?? "") { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) { status.Text = "无法打开项目。"; }
    }

    private void WriteLog(string line)
    {
        if (line == null) return;
        var safe = Regex.Replace(line, @"([a-z][a-z0-9+.-]*://)[^\s'""<>]+@", "$1[已隐藏]@", RegexOptions.IgnoreCase);
        safe = Regex.Replace(safe, @"\b([a-z0-9_-]*(?:password|secret|api[_-]?key|token)|authorization)\b\s*['""]?\s*[:=].*$", "$1=[已隐藏]", RegexOptions.IgnoreCase);
        lock (logLock) {
            try { if (output != null) output.WriteLine(safe); }
            catch (IOException) { }
        }
    }

    private void CloseLog()
    {
        lock (logLock) {
            if (output != null) output.Dispose();
            output = null;
        }
    }

    private static void DeleteMarker(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string readySignal = null, stopSignal = null;
        if (args.Length != 0) {
            if (args.Length != 5 || args[0] != "--headless" || args[1] != "--ready-file" || args[3] != "--stop-file") return 2;
            try {
                readySignal = Path.GetFullPath(args[2]);
                stopSignal = Path.GetFullPath(args[4]);
                if (!String.Equals(readySignal, args[2], StringComparison.OrdinalIgnoreCase)
                    || !String.Equals(stopSignal, args[4], StringComparison.OrdinalIgnoreCase)
                    || String.Equals(readySignal, stopSignal, StringComparison.OrdinalIgnoreCase)
                    || !Directory.Exists(Path.GetDirectoryName(readySignal)) || !Directory.Exists(Path.GetDirectoryName(stopSignal))
                    || File.Exists(readySignal) || File.Exists(stopSignal)
                    || Directory.Exists(readySignal) || Directory.Exists(stopSignal)) return 2;
            } catch (Exception e) {
                if (!(e is IOException || e is ArgumentException || e is NotSupportedException || e is UnauthorizedAccessException)) throw;
                return 2;
            }
        }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var root = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
        string installation;
        using (var sha = SHA256.Create()) {
            var normalized = root.TrimEnd(Path.DirectorySeparatorChar).ToUpperInvariant();
            installation = BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(normalized)), 0, 12).Replace("-", "");
        }
        bool created;
        using (var instance = new Mutex(true, "Local\\RenguOntology." + installation, out created)) {
            if (!created) {
                if (readySignal != null) return 1;
                MessageBox.Show("此目录的程序已在运行。", "仁谷本体平台", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 0;
            }
            Application.Run(new Launcher(root, installation, readySignal, stopSignal));
        }
        return Environment.ExitCode;
    }
}
