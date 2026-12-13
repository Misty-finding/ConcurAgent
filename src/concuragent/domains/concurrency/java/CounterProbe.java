package sample;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.LockSupport;

/** 仅供受控实验使用。等待有上限，持锁进入也不依赖其他线程完成。 */
final class CounterProbe {
    static volatile CountDownLatch batch;
    static final AtomicInteger hits = new AtomicInteger();
    static final ThreadLocal<Long> delay = new ThreadLocal<>();

    static void afterRead() {
        hits.incrementAndGet();
        CountDownLatch gate = batch;
        if (gate == null) return;
        gate.countDown();
        try {
            gate.await(30, TimeUnit.MILLISECONDS);
            LockSupport.parkNanos(delay.get());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted", e);
        }
    }

    private CounterProbe() {}
}
