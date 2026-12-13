package sample;

import java.util.ArrayList;
import java.util.Set;
import java.util.SplittableRandom;
import java.util.concurrent.*;

/** One fresh process per observation. Only the host decides the verdict. */
public final class CounterTrial {
    private static final int WORKERS = 8;
    private static final int REQUESTS = 24;

    private static int parallel(CounterService service, long seed, boolean controlled,
                                Set<Long> threads, boolean outerLock) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(WORKERS);
        int completed = 0;
        SplittableRandom random = new SplittableRandom(seed);
        try {
            for (int batch = 0; batch < REQUESTS / WORKERS; batch++) {
                CounterProbe.batch = controlled ? new CountDownLatch(WORKERS) : null;
                CyclicBarrier start = new CyclicBarrier(WORKERS);
                var futures = new ArrayList<Future<Void>>();
                for (int i = 0; i < WORKERS; i++) {
                    long delay = random.nextLong(1000, 500000);
                    futures.add(pool.submit(() -> {
                        threads.add(Thread.currentThread().getId());
                        CounterProbe.delay.set(delay);
                        start.await(5, TimeUnit.SECONDS);
                        if (outerLock) {
                            synchronized (service) {
                                service.increment();
                            }
                        } else {
                            service.increment();
                        }
                        return null;
                    }));
                }
                for (Future<Void> future : futures) {
                    future.get(6, TimeUnit.SECONDS);
                    completed++;
                }
            }
        } finally {
            pool.shutdownNow();
        }
        return completed;
    }

    public static void main(String[] args) throws Exception {
        String mode = args[0];
        long seed = Long.parseLong(args[1]);
        CounterService service = new CounterService();
        int initial = service.value();
        Set<Long> threads = ConcurrentHashMap.newKeySet();
        int completed = 0;
        if (mode.equals("serial")) {
            threads.add(Thread.currentThread().getId());
            for (int i = 0; i < REQUESTS; i++) {
                service.increment();
                completed++;
            }
        } else {
            completed = parallel(service, seed, mode.equals("controlled"), threads,
                                 mode.equals("outer"));
        }
        System.out.printf(
            "{\"mode\":\"%s\",\"seed\":%d,\"initial\":%d,\"completed\":%d,"
            + "\"threads\":%d,\"hits\":%d,\"actual\":%d}%n",
            mode, seed, initial, completed, threads.size(), CounterProbe.hits.get(), service.value());
    }
}
