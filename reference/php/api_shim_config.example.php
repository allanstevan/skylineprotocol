<?php
// Exemplo: copiar para fora do docroot como api_shim_config.php
// (640 allan:www-data — o php-fpm precisa ler; segredo nunca no repo).
// Rollback do passo 4: 'enabled' => false + reload php-fpm.
return [
    'enabled' => false,
    'url'     => 'http://127.0.0.1:5013/publish',
    'secret'  => '<shared-local-secret>',
    'timeout' => 12,
];
