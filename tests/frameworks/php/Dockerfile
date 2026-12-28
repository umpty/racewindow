FROM php:8.2-apache
COPY index.php /var/www/html/index.php
RUN printf '<Directory /var/www/html>\nFallbackResource /index.php\n</Directory>\n' > /etc/apache2/conf-enabled/route.conf \
 && touch /tmp/shop.db && chown www-data /tmp/shop.db && chmod 777 /tmp
