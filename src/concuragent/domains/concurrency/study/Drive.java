package cn.bugstack;

import com.alibaba.fastjson.JSON;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

public class Drive {
    private static String send(String id, String target, long paidAt) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(
            "http://127.0.0.1:8080/api/v1/gbm/trade/"+target+"_market_pay_order").openConnection();
        conn.setRequestMethod("POST");
        conn.setInstanceFollowRedirects(false);
        conn.setConnectTimeout(3000);
        conn.setReadTimeout(20000);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setDoOutput(true);
        conn.setRequestProperty("X-Trial",id);
        byte[] data = ("{\"userId\":\"cf-user\",\"source\":\"s01\",\"channel\":\"c01\","
            + "\"goodsId\":\"9890001\",\"activityId\":100123,\"outTradeNo\":\"CF0000000001\","
            + "\"notifyConfigVO\":{\"notifyType\":\"MQ\",\"notifyMQ\":\"fixture-unused\"}}")
            .getBytes(StandardCharsets.UTF_8);
        if (target.equals("settlement")) {
            data = ("{\"userId\":\"cf-user\",\"source\":\"s01\",\"channel\":\"c01\","
                + "\"outTradeNo\":\"CF0000000001\",\"outTradeTime\":" + paidAt + "}")
                .getBytes(StandardCharsets.UTF_8);
        }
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
        if (args[0].equals("prepare")) {
            String id = UUID.randomUUID().toString().replace("-","");
            System.out.println(id+" "+send(id,"lock",0));
            return;
        }
        final long paidAt = args[2].equals("settlement") ? Long.parseLong(args[4]) : 0;
        boolean serial = args[0].equals("serial");
        int width = serial ? 1 : 8;
        ExecutorService pool = Executors.newFixedThreadPool(width);
        boolean jittered=!args[1].equals("-");
        Random random=new Random(jittered?Long.parseLong(args[1]):0);
        System.out.println("CA_DRIVER "+args[0]+" "+width+" "+args[1]+" "+args[2]+" "+args[3]);
        try {
            for (int wave = 0; wave < 16/width; wave++) {
                CyclicBarrier gate = new CyclicBarrier(width);
                List<Future<String>> results = new ArrayList<>();
                for (int i = 0; i < width; i++) {
                    int jitter = !jittered ? 0 : random.nextInt(3);
                    String id=UUID.randomUUID().toString().replace("-","");
                    results.add(pool.submit(() -> {
                        gate.await(5, TimeUnit.SECONDS);
                        if(jitter!=0) Thread.sleep(jitter);
                        try { return id+" "+send(id,args[2],paidAt); } catch (Exception e) { return "0 ERROR"; }
                    }));
                }
                for (Future<String> r : results) System.out.println(r.get());
            }
        } finally {
            pool.shutdownNow();
        }
    }
}
