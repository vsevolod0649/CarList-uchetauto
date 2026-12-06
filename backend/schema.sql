CREATE TABLE IF NOT EXISTS users (
id_user INT AUTO_INCREMENT PRIMARY KEY,
phone VARCHAR(12)
);

CREATE TABLE IF NOT EXISTS autos (
id_auto INT AUTO_INCREMENT PRIMARY KEY,
id_user INT,
marka VARCHAR(20),
model VARCHAR(40),
year INT,
number VARCHAR(9),
photo VARCHAR(200),
probeg INT,
FOREIGN KEY(id_user) REFERENCES users(id_user)
);

CREATE TABLE IF NOT EXISTS zapravki (
id_zapravka INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
date_z DATE,
type VARCHAR(6),
obem FLOAT,
price FLOAT,
amount FLOAT,
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

CREATE TABLE IF NOT EXISTS documents (
id_document INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
type VARCHAR(10),
seria INT,
number INT,
ot DATE,
do DATE,
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

CREATE TABLE IF NOT EXISTS tos (
id_to INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
date_to DATE,
amount FLOAT,
descip VARCHAR(400),
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

CREATE TABLE IF NOT EXISTS remonts (
id_remont INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
date_r DATE,
amount FLOAT,
descip VARCHAR(400),
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

CREATE TABLE IF NOT EXISTS rashods (
id_rashod INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
amount FLOAT,
descip VARCHAR(400),
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

CREATE TABLE IF NOT EXISTS napoms (
id_napom INT AUTO_INCREMENT PRIMARY KEY,
id_auto INT,
datetime_n DATETIME,
descip VARCHAR(400),
FOREIGN KEY(id_auto) REFERENCES autos(id_auto)
);

INSERT INTO users(phone) SELECT '+79148566734' WHERE NOT EXISTS (SELECT 1 FROM users WHERE phone='+79148566734');
