package cn.bugstack;

import com.alibaba.fastjson.JSON;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

public class Drive {
    private static String send() throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(
            "http://127.0.0.1:8080/api/v1/gbm/trade/lock_market_pay_order").openConnection();
        conn.setRequestMethod("POST");
        conn.setInstanceFollowRedirects(false);
        conn.setConnectTimeout(3000);
        conn.setReadTimeout(20000);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setDoOutput(true);
        byte[] data = ("{\"userId\":\"cf-user\",\"source\":\"s01\",\"channel\":\"c01\","
            + "\"goodsId\":\"9890001\",\"activityId\":100123,\"outTradeNo\":\"CF0000000001\","
            + "\"notifyConfigVO\":{\"notifyType\":\"MQ\",\"notifyMQ\":\"fixture-unused\"}}")
            .getBytes(StandardCharsets.UTF_8);
        conn.setFixedLengthStreamingMode(data.length);
        try {
            try (java.io.OutputStream out = conn.getOutputStream()) { out.write(data); }
            int status = conn.getResponseCode();
            if (status != 200) return status + " ERROR";
            try (java.io.InputStream in = conn.getInputStream()) {
                String code = JSON.parseObject(in, Map.class).get("code").toString();
                return "200 " + (code.matches("[A-Za-z0-9]{4,8}") ? code : "?");
            }
        } finally {
            conn.disconnect();
        }
    }

    public static void main(String[] args) throws Exception {
        boolean serial = args[0].equals("serial");
        int width = serial ? 1 : 8;
        ExecutorService pool = Executors.newFixedThreadPool(width);
        Random random = new Random(17);
        try {
            for (int wave = 0; wave < 2; wave++) {
                CyclicBarrier gate = new CyclicBarrier(width);
                List<Future<String>> results = new ArrayList<>();
                for (int i = 0; i < width; i++) {
                    int jitter = serial ? 0 : random.nextInt(3);
                    results.add(pool.submit(() -> {
                        gate.await(5, TimeUnit.SECONDS);
                        Thread.sleep(jitter);
                        try { return send(); } catch (Exception e) { return "0 ERROR"; }
                    }));
                }
                for (Future<String> r : results) System.out.println(r.get());
            }
        } finally {
            pool.shutdownNow();
        }
    }
}
