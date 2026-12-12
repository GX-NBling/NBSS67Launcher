package nbss.bootstrap;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintStream;
import java.io.UnsupportedEncodingException;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.jar.JarFile;

/**
 * NBSS67 Java bootstrap.
 *
 * Reads the launch plan produced by the Python core, validates the runtime and
 * classpath, then starts Minecraft as a child JVM while mirroring its console
 * output to the launcher and to a log file.
 *
 * Compiled with --release 8 so that it can also supervise legacy Minecraft
 * versions that still require Java 8.
 */
public final class Main {
    private static final String TAG = "[NBSS] ";

    private Main() {
    }

    public static void main(String[] args) {
        forceUtf8Console();
        if (args.length < 1) {
            System.err.println(TAG + "缺少启动计划文件参数");
            System.exit(2);
        }
        int exitCode = 1;
        try {
            exitCode = run(Paths.get(args[0]));
        } catch (Exception exc) {
            System.err.println(TAG + "启动失败：" + exc);
            exc.printStackTrace(System.err);
        }
        System.exit(exitCode);
    }

    private static void forceUtf8Console() {
        try {
            System.setOut(new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8"));
            System.setErr(new PrintStream(new FileOutputStream(FileDescriptor.err), true, "UTF-8"));
        } catch (UnsupportedEncodingException ignored) {
            // UTF-8 is guaranteed by the Java platform; keep the defaults otherwise.
        }
    }

    private static int run(Path planPath) throws Exception {
        if (!Files.isRegularFile(planPath)) {
            throw new IOException("启动计划不存在: " + planPath);
        }
        Map<String, String> plan = readPlan(planPath);
        String javaPath = require(plan, "java");
        String cwd = require(plan, "cwd");
        String logPath = plan.containsKey("log") ? plan.get("log") : "";
        String version = plan.containsKey("version") ? plan.get("version") : "?";
        String mainClass = require(plan, "mainClass");
        List<String> gameArgs = readArgs(plan);

        File javaFile = new File(javaPath);
        if (!javaFile.isFile()) {
            throw new IOException("Java 可执行文件不存在: " + javaPath);
        }
        File cwdFile = new File(cwd);
        if (!cwdFile.isDirectory() && !cwdFile.mkdirs()) {
            throw new IOException("无法创建游戏目录: " + cwd);
        }

        validateClasspath(gameArgs, mainClass);

        Writer log = null;
        if (!logPath.isEmpty()) {
            try {
                Path logFile = Paths.get(logPath);
                if (logFile.getParent() != null) {
                    Files.createDirectories(logFile.getParent());
                }
                log = new BufferedWriter(new OutputStreamWriter(
                        new FileOutputStream(logPath, true), StandardCharsets.UTF_8));
            } catch (IOException exc) {
                System.err.println(TAG + "无法写入游戏日志，将继续启动: " + exc.getMessage());
            }
        }

        List<String> command = new ArrayList<String>();
        command.add(javaPath);
        command.addAll(gameArgs);
        ProcessBuilder builder = new ProcessBuilder(command);
        builder.directory(cwdFile);
        builder.redirectErrorStream(true);

        writeLine(log, TAG + "版本 " + version + "，Java " + javaPath);
        writeLine(log, TAG + "正在启动 Minecraft…");
        System.out.println(TAG + "版本 " + version + "，正在启动 Minecraft…");
        System.out.flush();

        Process process;
        try {
            process = builder.start();
        } catch (IOException exc) {
            writeLine(log, TAG + "无法创建游戏进程: " + exc.getMessage());
            closeQuietly(log);
            throw exc;
        }
        final Process child = process;
        Runtime.getRuntime().addShutdownHook(new Thread(new Runnable() {
            @Override
            public void run() {
                if (child.isAlive()) {
                    child.destroy();
                }
            }
        }));

        BufferedReader reader = new BufferedReader(new InputStreamReader(
                process.getInputStream(), StandardCharsets.UTF_8));
        String line;
        while ((line = reader.readLine()) != null) {
            System.out.println(line);
            System.out.flush();
            writeLine(log, line);
        }
        int code = process.waitFor();
        String message = TAG + "游戏进程已退出，代码 " + code;
        System.out.println(message);
        System.out.flush();
        writeLine(log, message);
        closeQuietly(log);
        return code;
    }

    private static Map<String, String> readPlan(Path path) throws IOException {
        Map<String, String> map = new TreeMap<String, String>();
        List<String> lines = Files.readAllLines(path, StandardCharsets.UTF_8);
        for (String line : lines) {
            String trimmed = line.trim();
            if (trimmed.isEmpty() || trimmed.startsWith("#")) {
                continue;
            }
            int idx = trimmed.indexOf('=');
            if (idx <= 0) {
                continue;
            }
            map.put(trimmed.substring(0, idx), trimmed.substring(idx + 1));
        }
        return map;
    }

    private static List<String> readArgs(Map<String, String> plan) throws IOException {
        TreeMap<Integer, String> ordered = new TreeMap<Integer, String>();
        for (Map.Entry<String, String> entry : plan.entrySet()) {
            if (!entry.getKey().startsWith("arg.")) {
                continue;
            }
            try {
                int index = Integer.parseInt(entry.getKey().substring(4));
                String value = new String(Base64.getDecoder().decode(entry.getValue()), StandardCharsets.UTF_8);
                ordered.put(index, value);
            } catch (RuntimeException exc) {
                throw new IOException("启动计划中的参数损坏: " + entry.getKey(), exc);
            }
        }
        return new ArrayList<String>(ordered.values());
    }

    private static String require(Map<String, String> plan, String key) throws IOException {
        String value = plan.get(key);
        if (value == null || value.isEmpty()) {
            throw new IOException("启动计划缺少字段: " + key);
        }
        return value;
    }

    /**
     * The launcher always generates explicit {@code -cp} / {@code -classpath}
     * plans.  {@code -jar} and wildcard entries are intentionally rejected:
     * this bootstrap only knows how to verify the exact file list written by
     * the launcher, and silently accepting an unverifiable form would turn the
     * preflight validation into a no-op.
     */
    private static void validateClasspath(List<String> args, String mainClass) throws IOException {
        List<String> entries = new ArrayList<String>();
        for (int i = 0; i < args.size(); i++) {
            String arg = args.get(i);
            if ("-jar".equals(arg)) {
                throw new IOException("bootstrap 仅支持 -cp/-classpath 启动计划，不支持 -jar");
            }
            if (("-cp".equals(arg) || "-classpath".equals(arg)) && i + 1 < args.size()) {
                String cp = args.get(i + 1);
                if (cp.indexOf('*') >= 0) {
                    throw new IOException("bootstrap 不支持通配符类路径，请使用启动器生成的显式文件列表");
                }
                String[] parts = cp.split(File.pathSeparator);
                for (String part : parts) {
                    if (!part.isEmpty()) {
                        entries.add(part);
                    }
                }
                break;
            }
        }
        if (entries.isEmpty()) {
            throw new IOException("启动参数中缺少 -cp 类路径");
        }
        List<String> missing = new ArrayList<String>();
        for (String entry : entries) {
            if (!new File(entry).isFile()) {
                missing.add(entry);
            }
        }
        if (!missing.isEmpty()) {
            throw new IOException("类路径中有 " + missing.size() + " 个文件缺失，首个为: " + missing.get(0));
        }
        String resource = mainClass.replace('.', '/') + ".class";
        for (String entry : entries) {
            JarFile jar = null;
            try {
                jar = new JarFile(entry);
                if (jar.getJarEntry(resource) != null) {
                    return;
                }
            } catch (IOException ignored) {
                // A non-jar classpath entry is allowed as long as another entry has the main class.
            } finally {
                if (jar != null) {
                    try {
                        jar.close();
                    } catch (IOException ignored) {
                    }
                }
            }
        }
        throw new IOException("类路径中找不到主类: " + mainClass);
    }

    private static void writeLine(Writer writer, String line) {
        if (writer == null) {
            return;
        }
        try {
            writer.write(line);
            writer.write('\n');
            writer.flush();
        } catch (IOException ignored) {
        }
    }

    private static void closeQuietly(Writer writer) {
        if (writer != null) {
            try {
                writer.close();
            } catch (IOException ignored) {
            }
        }
    }
}
