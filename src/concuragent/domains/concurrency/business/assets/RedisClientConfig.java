package cn.bugstack.config;

import java.util.Arrays;
import org.redisson.Redisson;
import org.redisson.api.NameMapper;
import org.redisson.api.RedissonClient;
import org.redisson.config.Config;
import org.redisson.config.ReadMode;
import org.redisson.codec.JsonJacksonCodec;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class RedisClientConfig {
    @Bean(destroyMethod = "shutdown")
    public RedissonClient redissonClient() {
        String prefix = System.getenv("REDIS_PREFIX");
        Config config = new Config();
        config.setCodec(JsonJacksonCodec.INSTANCE);
        config.useClusterServers()
            .addNodeAddress(Arrays.stream(System.getenv("REDIS_CLUSTER").split(","))
                .map(s -> "redis://" + s).toArray(String[]::new))
            .setUsername(System.getenv("REDIS_USER")).setPassword(System.getenv("REDIS_PASSWORD"))
            .setReadMode(ReadMode.MASTER).setMasterConnectionMinimumIdleSize(2)
            .setNameMapper(new NameMapper() {
                public String map(String name) { return prefix + name; }
                public String unmap(String name) {
                    return name.startsWith(prefix) ? name.substring(prefix.length()) : name;
                }
            });
        return Redisson.create(config);
    }
}
