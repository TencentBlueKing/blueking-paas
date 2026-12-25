import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { MysqlAddonResponse, MysqlConnectionResponse } from '../http/types.ts';
import {
  canAccessProdEnv,
  formatCredentialValue,
  getMysqlAdminUrl,
  getProdTabDot,
  isPreviewCreating,
  resolveMysqlEnvBodyView,
  resolveMysqlPanelView,
  shouldPollMysqlAddon,
} from './mysql-addon.ts';

const emptyConn = <S extends MysqlConnectionResponse['status']>(
  status: S,
): MysqlConnectionResponse<S> => ({
  status,
  host: null,
  port: null,
  name: null,
  username: null,
  password: null,
});

const activeConn = (
  patch: Partial<MysqlConnectionResponse<'active'>> = {},
): MysqlConnectionResponse<'active'> => ({
  status: 'active',
  host: '10.0.0.1',
  port: 3306,
  name: 'db-preview',
  username: 'user-preview',
  password: 'secret-value',
  ...patch,
});

const addon = (patch: Partial<MysqlAddonResponse> = {}): MysqlAddonResponse => ({
  enabled: false,
  preview: emptyConn('not_enabled'),
  prod: emptyConn('not_enabled'),
  ...patch,
});

test('resolveMysqlPanelView handles loading, load-error, onboarding, unavailable, and env views', () => {
  assert.equal(resolveMysqlPanelView(null, { loading: true, loadError: '' }), 'loading');
  assert.equal(resolveMysqlPanelView(null, { loading: false, loadError: '网络异常' }), 'load-error');
  assert.equal(resolveMysqlPanelView(addon(), { loading: false, loadError: '' }), 'onboarding');
  assert.equal(
    resolveMysqlPanelView(
      addon({ enabled: false, preview: emptyConn('requesting') }),
      { loading: false, loadError: '' },
    ),
    'onboarding',
  );
  // 上游不可用时不能当成未开通。
  assert.equal(
    resolveMysqlPanelView(
      addon({ enabled: false, preview: emptyConn('unavailable') }),
      { loading: false, loadError: '' },
    ),
    'unavailable',
  );
  assert.equal(
    resolveMysqlPanelView(
      addon({ enabled: true, preview: activeConn(), prod: emptyConn('not_published') }),
      { loading: false, loadError: '' },
    ),
    'env',
  );
});

test('not_published disables prod tab while not_provisioned, active, and unavailable enable it with status dots', () => {
  const notPublished = addon({
    enabled: true,
    preview: activeConn(),
    prod: emptyConn('not_published'),
  });
  assert.equal(canAccessProdEnv(notPublished), false);
  assert.equal(getProdTabDot(notPublished), null);

  const notProvisioned = addon({
    enabled: true,
    preview: activeConn(),
    prod: emptyConn('not_provisioned'),
  });
  assert.equal(canAccessProdEnv(notProvisioned), true);
  assert.equal(getProdTabDot(notProvisioned), 'pending');

  const bothActive = addon({
    enabled: true,
    preview: activeConn(),
    prod: activeConn({ host: '10.0.0.2', name: 'db-prod' }),
  });
  assert.equal(canAccessProdEnv(bothActive), true);
  assert.equal(getProdTabDot(bothActive), 'ready');

  const prodUnavailable = addon({
    enabled: true,
    preview: activeConn(),
    prod: emptyConn('unavailable'),
  });
  assert.equal(canAccessProdEnv(prodUnavailable), true);
  assert.equal(getProdTabDot(prodUnavailable), 'unavailable');
});

test('resolveMysqlEnvBodyView covers all preview and prod states', () => {
  const releasedPreviewProdActive = addon({
    enabled: true,
    preview: emptyConn('released'),
    prod: activeConn({ host: '10.0.0.2', name: 'db-prod' }),
  });
  assert.equal(resolveMysqlEnvBodyView(releasedPreviewProdActive, 'preview'), 'onboarding');
  assert.equal(resolveMysqlEnvBodyView(releasedPreviewProdActive, 'prod'), 'credentials');

  const prodNotProvisioned = addon({
    enabled: true,
    preview: activeConn(),
    prod: emptyConn('not_provisioned'),
  });
  assert.equal(resolveMysqlEnvBodyView(prodNotProvisioned, 'preview'), 'credentials');
  assert.equal(resolveMysqlEnvBodyView(prodNotProvisioned, 'prod'), 'prod-not-provisioned');

  const unavailableBoth = addon({
    enabled: true,
    preview: emptyConn('unavailable'),
    prod: emptyConn('unavailable'),
  });
  assert.equal(resolveMysqlEnvBodyView(unavailableBoth, 'preview'), 'unavailable');
  assert.equal(resolveMysqlEnvBodyView(unavailableBoth, 'prod'), 'unavailable');
});

test('polling and creating flags track requesting and local creation intent', () => {
  const disabled = addon();
  assert.equal(isPreviewCreating(disabled, false), false);
  assert.equal(shouldPollMysqlAddon(disabled, false), false);

  assert.equal(isPreviewCreating(disabled, true), true);
  assert.equal(shouldPollMysqlAddon(disabled, true), true);

  const requesting = addon({ enabled: false, preview: emptyConn('requesting') });
  assert.equal(isPreviewCreating(requesting, false), true);
  assert.equal(shouldPollMysqlAddon(requesting, false), true);
});

test('formatCredentialValue returns stringified fields only when active', () => {
  const conn = activeConn({ port: 3306, host: '10.0.0.1' });
  assert.equal(formatCredentialValue(conn, 'host'), '10.0.0.1');
  assert.equal(formatCredentialValue(conn, 'port'), '3306');
  assert.equal(formatCredentialValue(conn, 'username'), 'user-preview');
  assert.equal(formatCredentialValue(conn, 'password'), 'secret-value');

  assert.equal(formatCredentialValue(emptyConn('not_provisioned'), 'host'), '');
  assert.equal(formatCredentialValue(emptyConn('not_published'), 'port'), '');
  assert.equal(formatCredentialValue(null, 'name'), '');
});

test('getMysqlAdminUrl returns http(s) url only when active and non-empty', () => {
  assert.equal(
    getMysqlAdminUrl(activeConn({ admin_url: 'https://dbs.example.com/login?token=abc' })),
    'https://dbs.example.com/login?token=abc',
  );
  assert.equal(getMysqlAdminUrl(activeConn({ admin_url: null })), '');
  assert.equal(getMysqlAdminUrl(activeConn({ admin_url: '   ' })), '');
  assert.equal(getMysqlAdminUrl(activeConn({ admin_url: 'javascript:alert(1)' })), '');
  assert.equal(
    getMysqlAdminUrl({ ...emptyConn('not_provisioned'), admin_url: 'https://dbs.example.com' }),
    '',
  );
  assert.equal(getMysqlAdminUrl(null), '');
});
