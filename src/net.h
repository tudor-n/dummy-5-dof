// WiFi link: the same line protocol as the USB serial, over TCP port 3333 on dummy.local, behind a login.
#pragma once
#include <stdbool.h>
#include <stddef.h>

#define NET_PORT     3333
#define NET_HOSTNAME "dummy"      // mDNS: dummy.local
#define NET_LINE_MAX 128

typedef struct { char line[NET_LINE_MAX]; int fd; } net_line_t;

void net_start(void);                                   // joins the saved network, if there is one
bool net_next_line(net_line_t *out);                    // a command from the logged-in client; never blocks
void net_reply(int fd, const char *s);                  // answer it (dropped if that client is gone)
void net_set_credentials(const char *ssid, const char *pass);   // saved on the ESP32; ssid "" forgets
void net_status(char *out, size_t n);                   // "W <off|connecting|up> <ip|-> <paired|unpaired> <ssid>\n"
bool net_pair(char hex_out[65]);                        // new login key, old one revoked; false with the radio off
