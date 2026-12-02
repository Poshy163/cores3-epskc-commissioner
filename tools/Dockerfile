# mbedTLS built with EC-JPAKE enabled, for the Thread 1.4 ePSKc commissioner flow.
# Distro mbedtls packages ship with MBEDTLS_KEY_EXCHANGE_ECJPAKE_ENABLED off,
# so we build from source with it switched on.
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

# python3-jsonschema / jinja2 are needed by mbedtls' PSA driver-wrapper codegen.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git python3 python3-jsonschema python3-jinja2 \
        ca-certificates iproute2 iputils-ping \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
# The release commit pins the framework and TF-PSA-Crypto submodules as well.
RUN git clone --depth 1 --branch mbedtls-4.1.2 --recurse-submodules --shallow-submodules \
        https://github.com/Mbed-TLS/mbedtls.git \
 && test "$(git -C mbedtls rev-parse HEAD)" = 8808d31cdffb1a2c82645a531a96a0f26dd3e8c3

WORKDIR /src/mbedtls
# The TLS key exchange uses TF-PSA-Crypto's J-PAKE primitive.
RUN python3 scripts/config.py set MBEDTLS_KEY_EXCHANGE_ECJPAKE_ENABLED \
 && python3 scripts/config.py set PSA_WANT_ALG_JPAKE

# An in-tree build puts the example clients and test helpers where ssl-opt.sh expects them.
RUN cmake -S . -B . -DCMAKE_BUILD_TYPE=Release -DENABLE_TESTING=OFF \
 && cmake --build . --parallel "$(nproc)" \
 && cmake --install .

# Check the compiled configuration. All of these features are required by the
# commissioner's Thread DTLS ciphersuite.
RUN set -e; for feature in MBEDTLS_KEY_EXCHANGE_ECJPAKE_ENABLED PSA_WANT_ALG_JPAKE \
        MBEDTLS_SSL_PROTO_TLS1_2 MBEDTLS_SSL_PROTO_DTLS MBEDTLS_SSL_DTLS_ANTI_REPLAY \
        MBEDTLS_SSL_DTLS_HELLO_VERIFY PSA_WANT_ALG_CCM PSA_WANT_KEY_TYPE_AES \
        PSA_WANT_ECC_SECP_R1_256 PSA_WANT_ALG_SHA_256; do \
        ./programs/test/query_compile_time_config "$feature"; \
    done

COPY epskc_commissioner.c meshcop_codec.h /src/
RUN cc -O2 -Wall -Wextra -Werror=implicit-function-declaration /src/epskc_commissioner.c \
        -lmbedtls -lmbedx509 -ltfpsacrypto -o /usr/local/bin/epskc_commissioner

COPY tests/commissioner_loopback_peer.c test_desktop_commissioner.py /src/
RUN --network=none cc -O2 -Wall -Wextra -Werror /src/commissioner_loopback_peer.c \
        -lmbedtls -lmbedx509 -ltfpsacrypto -o /tmp/commissioner_peer \
 && python3 /src/test_desktop_commissioner.py /usr/local/bin/epskc_commissioner /tmp/commissioner_peer \
 && rm /tmp/commissioner_peer

WORKDIR /work
