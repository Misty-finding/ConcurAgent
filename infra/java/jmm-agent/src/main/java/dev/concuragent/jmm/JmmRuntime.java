package dev.concuragent.jmm;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.locks.ReentrantLock;

/** Scope-limited events. The collector lock is never exported as application synchronization. */
public final class JmmRuntime {
    private static final ReentrantLock SERIAL = new ReentrantLock();
    private static final IdentityHashMap<Object, Long> OBJECTS = new IdentityHashMap<>();
    private static final Map<String, Integer> LOCATIONS = new LinkedHashMap<>();
    private static final Set<String> GAPS = new LinkedHashSet<>();
    private static final Map<Long, Long> SEQUENCES = new HashMap<>();
    private static final List<String> TRANSFORMS = new ArrayList<>();
    private static String attempt;
    private static long bytes;
    private static final int MAX_BYTES = 4 * 1024 * 1024;
    private static BufferedWriter writer;
    private static Path directory;
    private static long total, dropped;
    private static int maximum = 1000000;
    private static boolean closed;

    private JmmRuntime() {}

    public static void initialize(Properties options) throws IOException {
        maximum = Integer.parseInt(options.getProperty("max_events"));
        attempt = options.getProperty("attempt");
        if (!attempt.matches("[a-f0-9]{32}") || maximum < 1 || maximum > 16384)
            throw new IllegalArgumentException("invalid collector limits");
        directory = Paths.get(Objects.requireNonNull(System.getenv("CCT_OUTPUT_DIR")));
        Files.createDirectories(directory);
        // CREATE_NEW prevents two JVMs from silently merging unrelated object identities.
        writer = Files.newBufferedWriter(directory.resolve("jvm-events.jsonl"),
                StandardCharsets.UTF_8, StandardOpenOption.CREATE_NEW);
        Runtime.getRuntime().addShutdownHook(new Thread(JmmRuntime::finish, "concuragent-jmm-flush"));
    }

    public static void transformed(String name, ClassLoader loader, byte[] before, byte[] after)
            throws java.security.NoSuchAlgorithmException {
        var sha = java.security.MessageDigest.getInstance("SHA-256");
        var hex = HexFormat.of();
        SERIAL.lock();
        try {
            TRANSFORMS.add("{\"class\":" + quote(name) + ",\"loader\":" + identity(loader)
                + ",\"before\":" + quote(hex.formatHex(sha.digest(before)))
                + ",\"after\":" + quote(hex.formatHex(sha.digest(after))) + "}");
        } finally { SERIAL.unlock(); }
    }

    public static int location(String className, String method, String source, int line) {
        SERIAL.lock();
        try {
            String key = className + "#" + method + "@" + source + ":" + line;
            return LOCATIONS.computeIfAbsent(key, ignored -> LOCATIONS.size() + 1);
        } finally { SERIAL.unlock(); }
    }

    public static void gap(String reason) {
        SERIAL.lock();
        try { if (GAPS.size() < 100) GAPS.add(reason); }
        finally { SERIAL.unlock(); }
    }

    public static void begin() { SERIAL.lock(); }
    public static void end() { SERIAL.unlock(); }

    public static void initializeClass(Class<?> type) {
        // Do not hold SERIAL while waiting for another thread's class initializer.
        try { Class.forName(type.getName(), true, type.getClassLoader()); }
        catch (ClassNotFoundException impossible) { throw new IllegalStateException(impossible); }
    }

    private static long identity(Object object) {
        if (object == null) return 0;
        Long id = OBJECTS.get(object);
        if (id == null) {
            if (OBJECTS.size() >= maximum) {
                GAPS.add("object identity budget exceeded");
                return 0;
            }
            id = (long) OBJECTS.size() + 1;
            OBJECTS.put(object, id);
        }
        return id;
    }

    /** Called inside the serialized interval that contains the original successful access. */
    public static void event(Object object, String variable, String kind, int location) {
        SERIAL.lock();
        try {
            if (closed || writer == null || total >= maximum) { dropped++; return; }
            long thread = Thread.currentThread().getId();
            long seq = SEQUENCES.merge(thread, 1L, Long::sum);
            long target = object instanceof Thread ? ((Thread) object).getId() : 0;
            String row = "{\"sequence\":" + (total+1) + ",\"thread_sequence\":" + seq
                    + ",\"thread_id\":" + thread + ",\"object_id\":" + identity(object)
                    + ",\"target_thread\":" + target + ",\"location\":" + location
                    + ",\"event\":" + quote(kind) + ",\"variable\":" + quote(variable) + "}\n";
            int length = row.getBytes(StandardCharsets.UTF_8).length;
            if (bytes + length > MAX_BYTES) { dropped++; return; }
            writer.write(row);
            bytes += length;
            total++;
        } catch (IOException failure) {
            dropped++;
            GAPS.add("event writer failed: " + failure.getClass().getSimpleName());
        } finally { SERIAL.unlock(); }
    }

    public static void joined(Thread child, int location) {
        // A timed/interrupted join does not imply termination.
        if (!child.isAlive()) event(child, "thread", "JOIN", location);
    }

    public static void atomic(Object object, String method, boolean success, int location) {
        String kind;
        if (method.equals("get")) kind = "ATOMIC_READ";
        else if (method.equals("set")) kind = "ATOMIC_WRITE";
        else if (method.equals("compareAndSet")) kind = success ? "CAS_SUCCESS" : "CAS_FAILURE";
        else kind = "ATOMIC_RMW";
        event(object, "atomic.value", kind, location);
    }

    private static String quote(String value) {
        return "\"" + value.replace("\\", "\\\\").replace("\"", "\\\"")
                .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + "\"";
    }

    private static void finish() {
        SERIAL.lock();
        try {
            closed = true;
            if (writer == null) return;
            writer.close();
            StringBuilder locations = new StringBuilder("{");
            for (Map.Entry<String, Integer> entry : LOCATIONS.entrySet()) {
                if (locations.length() > 1) locations.append(',');
                locations.append(quote(entry.getValue().toString())).append(':').append(quote(entry.getKey()));
            }
            locations.append('}');
            Files.writeString(directory.resolve("jvm-locations.json"), locations.toString());
            StringJoiner gaps = new StringJoiner(",", "[", "]");
            GAPS.forEach(value -> gaps.add(quote(value)));
            Files.writeString(directory.resolve("transform.json"), "[" + String.join(",", TRANSFORMS) + "]");
            Files.writeString(directory.resolve("jvm-collector.json"),
                    "{\"schema_version\":1,\"attempt\":" + quote(attempt) + ",\"pid\":" + ProcessHandle.current().pid()
                    + ",\"bytes\":" + bytes + ",\"max_events\":" + maximum
                    + ",\"model\":\"jvm_scoped_v1\",\"complete\":true,\"events\":" + total
                    + ",\"dropped\":" + dropped + ",\"gaps\":" + gaps
                    + ",\"scope\":\"application classes; JDK and third-party internals excluded\"}");
        } catch (IOException failure) {
            System.err.println("ConcurAgent JVM collector could not finish: " + failure);
        } finally { SERIAL.unlock(); }
    }
}
