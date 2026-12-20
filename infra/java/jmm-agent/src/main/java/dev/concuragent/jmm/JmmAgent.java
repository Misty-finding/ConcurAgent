package dev.concuragent.jmm;

import java.io.*;
import java.lang.instrument.*;
import java.nio.file.*;
import java.security.ProtectionDomain;
import java.util.*;
import org.objectweb.asm.*;
import org.objectweb.asm.commons.AdviceAdapter;

/** Captures scoped bytecode accesses and selected synchronization without evaluating operands twice. */
public final class JmmAgent {
    private record FieldInfo(int flags, String owner) {}
    private static final String RUNTIME = "dev/concuragent/jmm/JmmRuntime";
    private static final Set<String> ATOMICS = Set.of("java/util/concurrent/atomic/AtomicInteger",
            "java/util/concurrent/atomic/AtomicLong", "java/util/concurrent/atomic/AtomicBoolean",
            "java/util/concurrent/atomic/AtomicReference");
    private static final Set<String> ATOMIC_METHODS = Set.of("get", "set", "compareAndSet",
            "getAndSet", "getAndIncrement", "incrementAndGet", "getAndDecrement", "decrementAndGet",
            "getAndAdd", "addAndGet");

    public static void premain(String filename, Instrumentation instrumentation) throws IOException {
        Properties options = new Properties();
        try (Reader reader = Files.newBufferedReader(Paths.get(filename))) { options.load(reader); }
        Set<String> includes = new HashSet<>(Arrays.asList(options.getProperty("includes", "").split(",")));
        Set<String> regions = new HashSet<>(Arrays.asList(options.getProperty("regions", "").split(",")));
        if (includes.contains("")) throw new IllegalArgumentException("Explicit application includes required");
        JmmRuntime.initialize(options);
        instrumentation.addTransformer(new ClassFileTransformer() {
            @Override public byte[] transform(ClassLoader loader, String name, Class<?> cls,
                                              ProtectionDomain domain, byte[] original) {
                if (name == null || name.startsWith("dev/concuragent/") ||
                        includes.stream().noneMatch(prefix -> name.equals(prefix) || name.startsWith(prefix + "$"))) return null;
                try {
                    byte[] transformed = transformClass(loader, name, original, regions);
                    JmmRuntime.transformed(name, loader, original, transformed);
                    return transformed;
                }
                catch (Throwable error) {
                    JmmRuntime.gap("transformation failed " + name + ": " + error.getClass().getSimpleName());
                    return null;
                }
            }
        });
    }

    private static byte[] transformClass(ClassLoader loader, String owner, byte[] bytes, Set<String> regions) {
        ClassReader reader = new ClassReader(bytes);
        ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_FRAMES | ClassWriter.COMPUTE_MAXS) {
            @Override protected String getCommonSuperClass(String left, String right) {
                try {
                    ClassLoader selected = loader == null ? ClassLoader.getSystemClassLoader() : loader;
                    Class<?> a = Class.forName(left.replace('/', '.'), false, selected);
                    Class<?> b = Class.forName(right.replace('/', '.'), false, selected);
                    if (a.isAssignableFrom(b)) return left;
                    if (b.isAssignableFrom(a)) return right;
                    if (a.isInterface() || b.isInterface()) return "java/lang/Object";
                    do { a = a.getSuperclass(); } while (!a.isAssignableFrom(b));
                    return a.getName().replace('.', '/');
                } catch (ClassNotFoundException failure) {
                    throw new IllegalStateException("Cannot resolve stack frame types", failure);
                }
            }
        };
        reader.accept(new ClassVisitor(Opcodes.ASM9, writer) {
            String source = "unknown";
            @Override public void visitSource(String file, String debug) { source = file; super.visitSource(file, debug); }
            @Override public MethodVisitor visitMethod(int access, String method, String descriptor,
                                                       String signature, String[] exceptions) {
                MethodVisitor next = super.visitMethod(access, method, descriptor, signature, exceptions);
                if ((access & (Opcodes.ACC_ABSTRACT | Opcodes.ACC_NATIVE)) != 0) return next;
                return new Visitor(next, access, method, descriptor, owner, source, loader,
                        regions.contains(owner.replace('/', '.') + "#" + method));
            }
        }, ClassReader.EXPAND_FRAMES);
        return writer.toByteArray();
    }

    private static final class Visitor extends AdviceAdapter {
        private final String owner, method, source;
        private final ClassLoader loader;
        private final boolean synchronizedMethod, staticMethod, region;
        private final Label body = new Label();
        private boolean entered;
        private int line = 0;
        private final List<Object[]> originalHandlers = new ArrayList<>();

        Visitor(MethodVisitor visitor, int access, String method, String desc, String owner,
                String source, ClassLoader loader, boolean region) {
            super(Opcodes.ASM9, visitor, access, method, desc);
            this.owner = owner; this.method = method + desc; this.source = source; this.loader = loader;
            this.region = region;
            synchronizedMethod = (access & Opcodes.ACC_SYNCHRONIZED) != 0;
            staticMethod = (access & Opcodes.ACC_STATIC) != 0;
        }

        private void runtime(String method, String desc) {
            super.visitMethodInsn(INVOKESTATIC, RUNTIME, method, desc, false);
        }
        private int location() { return JmmRuntime.location(owner.replace('/', '.'), method, source, line); }
        private void receiver() { if (staticMethod) visitLdcInsn(Type.getObjectType(owner)); else loadThis(); }
        private void event(String kind) {
            receiver(); push(""); push(kind); push(location());
            runtime("event", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/String;I)V");
        }
        @Override public void visitLineNumber(int number, Label label) { line = number; super.visitLineNumber(number, label); }
        @Override protected void onMethodEnter() {
            entered = true;
            if (synchronizedMethod) event("ACQUIRE");
            if (region) event("BEGIN");
            mark(body);
        }
        private void exiting() {
            if (region) event("END");
            if (synchronizedMethod) event("RELEASE");
        }
        @Override protected void onMethodExit(int opcode) { if (opcode != ATHROW) exiting(); }
        @Override public void visitTryCatchBlock(Label start, Label end, Label handler, String type) {
            // Cleanup must precede application handlers, otherwise an access exception leaks SERIAL.
            originalHandlers.add(new Object[] { start, end, handler, type });
        }
        @Override public void visitMaxs(int stack, int locals) {
            for (Object[] handler : originalHandlers)
                super.visitTryCatchBlock((Label) handler[0], (Label) handler[1], (Label) handler[2], (String) handler[3]);
            if (entered && (region || synchronizedMethod)) {
                Label end = mark(), handler = new Label();
                super.visitTryCatchBlock(body, end, handler, null);
                mark(handler); exiting(); super.visitInsn(ATHROW);
            }
            super.visitMaxs(stack, locals);
        }

        @Override public void visitInsn(int opcode) {
            if (entered && (opcode == MONITORENTER || opcode == MONITOREXIT)) {
                int object = newLocal(Type.getType(Object.class));
                dup(); storeLocal(object);
                if (opcode == MONITOREXIT) {
                    loadLocal(object); push(""); push("RELEASE"); push(location());
                    runtime("event", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/String;I)V");
                }
                super.visitInsn(opcode);
                if (opcode == MONITORENTER) {
                    loadLocal(object); push(""); push("ACQUIRE"); push(location());
                    runtime("event", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/String;I)V");
                }
            } else super.visitInsn(opcode);
        }

        private FieldInfo fieldInfo(String className, String field, String descriptor, int depth) {
            if (className == null || depth > 32) return new FieldInfo(-1, className);
            final int[] result = {-1};
            try (InputStream stream = loader == null
                    ? ClassLoader.getSystemResourceAsStream(className + ".class")
                    : loader.getResourceAsStream(className + ".class")) {
                if (stream == null) return new FieldInfo(-1, className);
                ClassReader definition = new ClassReader(stream);
                definition.accept(new ClassVisitor(Opcodes.ASM9) {
                    @Override public FieldVisitor visitField(int flags, String name, String desc, String sign, Object value) {
                        if (name.equals(field) && desc.equals(descriptor)) result[0] = flags;
                        return null;
                    }
                }, ClassReader.SKIP_CODE | ClassReader.SKIP_DEBUG | ClassReader.SKIP_FRAMES);
                if (result[0] >= 0) return new FieldInfo(result[0], className);
                for (String implemented : definition.getInterfaces()) {
                    FieldInfo found = fieldInfo(implemented, field, descriptor, depth + 1);
                    if (found.flags() >= 0) return found;
                }
                return fieldInfo(definition.getSuperName(), field, descriptor, depth + 1);
            } catch (IOException failure) { return new FieldInfo(-1, className); }
        }

        /** The protected interval includes the actual access; a throwing access never leaks the collector lock. */
        @Override public void visitFieldInsn(int opcode, String className, String field, String descriptor) {
            if (!entered || className.startsWith("java/") || className.startsWith("dev/concuragent/")) {
                super.visitFieldInsn(opcode, className, field, descriptor); return;
            }
            boolean write = opcode == PUTFIELD || opcode == PUTSTATIC;
            boolean instance = opcode == PUTFIELD || opcode == GETFIELD;
            FieldInfo metadata = fieldInfo(className, field, descriptor, 0);
            String declaredOwner = metadata.owner() == null ? className : metadata.owner();
            Type type = Type.getType(descriptor);
            int value = newLocal(type), object = newLocal(Type.getType(Object.class));
            if (write) storeLocal(value);
            if (instance) storeLocal(object);
            if (!instance) {
                visitLdcInsn(Type.getObjectType(declaredOwner));
                runtime("initializeClass", "(Ljava/lang/Class;)V");
            }
            runtime("begin", "()V");
            Label start = mark(), end = new Label(), handler = new Label(), done = new Label();
            if (instance) loadLocal(object);
            if (write) loadLocal(value);
            super.visitFieldInsn(opcode, className, field, descriptor);
            if (!write) storeLocal(value);
            if (instance) loadLocal(object); else visitLdcInsn(Type.getObjectType(declaredOwner));
            push(declaredOwner.replace('/', '.') + "." + field + ":" + descriptor);
            int flags = metadata.flags();
            if (flags < 0) JmmRuntime.gap("unresolved field semantics " + className + "." + field);
            push(((flags & ACC_VOLATILE) != 0 ? "VOLATILE_" : "") + (write ? "WRITE" : "READ"));
            push(location()); runtime("event", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/String;I)V");
            mark(end); runtime("end", "()V"); goTo(done);
            mark(handler); runtime("end", "()V"); super.visitInsn(ATHROW);
            super.visitTryCatchBlock(start, end, handler, null);
            mark(done); if (!write) loadLocal(value);
        }

        @Override public void visitMethodInsn(int opcode, String className, String name, String descriptor, boolean itf) {
            if (!entered || opcode == INVOKESTATIC || name.equals("<init>")) {
                super.visitMethodInsn(opcode, className, name, descriptor, itf); return;
            }
            boolean atomic = ATOMICS.contains(className) && ATOMIC_METHODS.contains(name);
            boolean startThread = className.equals("java/lang/Thread") && name.equals("start") && descriptor.equals("()V");
            boolean joinThread = className.equals("java/lang/Thread") && name.equals("join");
            boolean lockType = className.equals("java/util/concurrent/locks/Lock") || className.equals("java/util/concurrent/locks/ReentrantLock");
            boolean acquire = lockType && (name.equals("lock") || name.equals("lockInterruptibly") || name.equals("tryLock"));
            boolean release = lockType && name.equals("unlock");
            if (!atomic && !startThread && !joinThread && !acquire && !release) {
                if ((className.startsWith("java/util/concurrent/atomic/") && !name.equals("toString"))
                        || className.equals("java/lang/invoke/VarHandle") || className.contains("Unsafe")
                        || name.equals("wait") || name.equals("notify") || name.equals("notifyAll")
                        || className.contains("/Condition") || className.contains("LockSupport"))
                    JmmRuntime.gap("unsupported synchronization " + className + "#" + name);
                super.visitMethodInsn(opcode, className, name, descriptor, itf); return;
            }
            Type[] arguments = Type.getArgumentTypes(descriptor);
            int[] values = new int[arguments.length];
            for (int i = arguments.length - 1; i >= 0; i--) { values[i] = newLocal(arguments[i]); storeLocal(values[i]); }
            int object = newLocal(Type.getType(Object.class)); storeLocal(object);
            Type result = Type.getReturnType(descriptor);
            int returned = result.equals(Type.VOID_TYPE) ? -1 : newLocal(result);
            boolean guarded = atomic || startThread || release;
            if (guarded) runtime("begin", "()V");
            Label before = mark(), after = new Label(), handler = new Label(), done = new Label();
            loadLocal(object);
            for (int value : values) loadLocal(value);
            super.visitMethodInsn(opcode, className, name, descriptor, itf);
            if (returned >= 0) storeLocal(returned);
            if (joinThread) {
                loadLocal(object); push(location()); runtime("joined", "(Ljava/lang/Thread;I)V");
            } else if (atomic) {
                loadLocal(object); push(name);
                if (name.equals("compareAndSet")) loadLocal(returned); else push(true);
                push(location()); runtime("atomic", "(Ljava/lang/Object;Ljava/lang/String;ZI)V");
            } else {
                Label skipped = new Label();
                if (acquire && name.equals("tryLock")) { loadLocal(returned); ifZCmp(EQ, skipped); }
                loadLocal(object); push(""); push(startThread ? "FORK" : acquire ? "ACQUIRE" : "RELEASE");
                push(location()); runtime("event", "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/String;I)V");
                mark(skipped);
            }
            mark(after);
            if (guarded) {
                runtime("end", "()V"); goTo(done);
                mark(handler); runtime("end", "()V"); super.visitInsn(ATHROW);
                super.visitTryCatchBlock(before, after, handler, null);
            }
            mark(done); if (returned >= 0) loadLocal(returned);
        }
    }
}
