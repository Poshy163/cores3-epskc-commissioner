/* Synthetic Thread Border Agent for test_desktop_commissioner.py. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <winsock2.h>
#else
#include <netinet/in.h>
#include <sys/socket.h>
#endif

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/net_sockets.h"
#include "mbedtls/ssl.h"
#include "mbedtls/timing.h"

static void check(int ret, const char *operation)
{
    if (ret != 0) {
        fprintf(stderr, "peer: %s failed (%d)\n", operation, ret);
        exit(1);
    }
}

/* A CON POST with URI path segments "c" and the requested two-letter URI. */
static void receive_post(mbedtls_ssl_context *ssl, const char *uri, unsigned char *ack)
{
    unsigned char buf[256];
    int n = mbedtls_ssl_read(ssl, buf, sizeof(buf));
    if (n < 9 || buf[0] != 0x40 || buf[1] != 2 || buf[4] != 0xb1 ||
        buf[5] != 'c' || buf[6] != 2 || memcmp(buf + 7, uri, 2) != 0) {
        fprintf(stderr, "peer expected POST /c/%s, read %d\n", uri, n);
        exit(1);
    }
    printf("POST /c/%s\n", uri);
    fflush(stdout);
    ack[0] = 0x60;
    ack[1] = 0x44; /* piggybacked 2.04 Changed */
    ack[2] = buf[2];
    ack[3] = buf[3];
}

static void reply(mbedtls_ssl_context *ssl, unsigned char *ack,
                  const unsigned char *payload, size_t len)
{
    ack[4] = 0xff;
    memcpy(ack + 5, payload, len);
    int n = mbedtls_ssl_write(ssl, ack, 5 + len);
    if (n != (int) (5 + len)) {
        fprintf(stderr, "peer response write returned %d\n", n);
        exit(1);
    }
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    const char *mode = argv[1];
    const int silent_petition = strcmp(mode, "silent-petition") == 0;
    const int silent_dataset = strcmp(mode, "silent-dataset") == 0;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context rng;
    mbedtls_net_context listener, client;
    mbedtls_ssl_config conf;
    mbedtls_ssl_context ssl;
    mbedtls_timing_delay_context timer = {0};
    static const unsigned char password[] = "123456789";
    static const int suites[] = {MBEDTLS_TLS_ECJPAKE_WITH_AES_128_CCM_8, 0};
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&rng);
    mbedtls_net_init(&listener);
    mbedtls_net_init(&client);
    mbedtls_ssl_config_init(&conf);
    mbedtls_ssl_init(&ssl);

    check(mbedtls_ctr_drbg_seed(&rng, mbedtls_entropy_func, &entropy, NULL, 0), "seed");
    check(mbedtls_ssl_config_defaults(&conf, MBEDTLS_SSL_IS_SERVER,
          MBEDTLS_SSL_TRANSPORT_DATAGRAM, MBEDTLS_SSL_PRESET_DEFAULT), "config");
    mbedtls_ssl_conf_rng(&conf, mbedtls_ctr_drbg_random, &rng);
    mbedtls_ssl_conf_ciphersuites(&conf, suites);
    mbedtls_ssl_conf_dtls_cookies(&conf, NULL, NULL, NULL);
    mbedtls_ssl_conf_read_timeout(&conf, (silent_petition || silent_dataset) ? 8000 : 2000);
    check(mbedtls_ssl_setup(&ssl, &conf), "ssl setup");
    check(mbedtls_ssl_set_hs_ecjpake_password(&ssl, password, sizeof(password) - 1), "password");

    check(mbedtls_net_bind(&listener, "127.0.0.1", "0", MBEDTLS_NET_PROTO_UDP), "bind");
    struct sockaddr_in addr = {0};
#ifdef _WIN32
    int addrlen = sizeof(addr);
#else
    socklen_t addrlen = sizeof(addr);
#endif
    check(getsockname(listener.fd, (struct sockaddr *) &addr, &addrlen), "getsockname");
    printf("%u\n", (unsigned) ntohs(addr.sin_port));
    fflush(stdout);
    check(mbedtls_net_accept(&listener, &client, NULL, 0, NULL), "accept");
    mbedtls_ssl_set_bio(&ssl, &client, mbedtls_net_send, mbedtls_net_recv, mbedtls_net_recv_timeout);
    mbedtls_ssl_set_timer_cb(&ssl, &timer, mbedtls_timing_set_delay, mbedtls_timing_get_delay);
    check(mbedtls_ssl_handshake(&ssl), "handshake");

    unsigned char ack[64];
    unsigned char state[] = {16, 1, 1};
    static const unsigned char dataset[] = {0, 3, 0, 0, 15, 3, 8, 'l','o','o','p','b','a','c','k'};
    receive_post(&ssl, "cp", ack);
    if (strcmp(mode, "reject-petition") == 0) {
        state[2] = 0xff;
        reply(&ssl, ack, state, sizeof(state));
    } else if (!silent_petition && strcmp(mode, "close-petition") != 0) {
        reply(&ssl, ack, state, sizeof(state));
        receive_post(&ssl, "ag", ack);
        if (strcmp(mode, "success") == 0 || silent_dataset) {
            /* The border agent acknowledges the dataset request immediately.
             * The silent dataset case withholds the separate response. */
            ack[1] = 0;
            if (mbedtls_ssl_write(&ssl, ack, 4) != 4) return 1;
        }
        if (strcmp(mode, "success") == 0) {
            ack[0] = 0x50;
            ack[1] = 0x45; /* 2.05 Content */
            ack[2] = 0x70;
            ack[3] = 1;
            reply(&ssl, ack, dataset, sizeof(dataset));
        }
    }
    if (strcmp(mode, "close-petition") == 0 || strcmp(mode, "close-dataset") == 0) {
        check(mbedtls_ssl_close_notify(&ssl), "close_notify");
    }

    /* Keep the silent connection alive and catch an unexpected next request in
     * all failure cases. A client may exit without a DTLS close notification. */
    unsigned char unexpected[256];
    int n = mbedtls_ssl_read(&ssl, unexpected, sizeof(unexpected));
    if (n != 0 && n != MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY && n != MBEDTLS_ERR_SSL_TIMEOUT) {
        fprintf(stderr, "peer expected end of exchange, read %d\n", n);
        return 1;
    }
    mbedtls_net_free(&client);
    mbedtls_net_free(&listener);
    mbedtls_ssl_free(&ssl);
    mbedtls_ssl_config_free(&conf);
    mbedtls_ctr_drbg_free(&rng);
    mbedtls_entropy_free(&entropy);
    return 0;
}
