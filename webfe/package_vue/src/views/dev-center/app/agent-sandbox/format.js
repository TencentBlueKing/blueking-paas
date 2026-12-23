/*
 * TencentBlueKing is pleased to support the open source community by making
 * 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
 * Copyright (C) Tencent. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except
 * in compliance with the License. You may obtain a copy of the License at
 *
 *     http://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under
 * the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
 * either express or implied. See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * We undertake not to change the open source license (MIT license) applicable
 * to the current version of the project delivered to anyone in the future.
 */

import dayjs from '@/common/dayjs';
import i18n from '@/language/i18n';
import { EMPTY_TEXT, isNil } from './utils';

export function displayValue(value) {
  return isNil(value) || value === '' ? EMPTY_TEXT : value;
}

export function formatMemory(value) {
  if (isNil(value)) return EMPTY_TEXT;
  return value < 1024 ? `${value} MB` : `${Number((value / 1024).toFixed(2))} GiB`;
}

export function formatResources(resource) {
  const cpu = isNil(resource.cpu_count) ? EMPTY_TEXT : `${resource.cpu_count}C`;
  return `${cpu} / ${formatMemory(resource.memory_mb)} / ${formatMemory(resource.disk_size_mb)}`;
}

function parseSandboxTime(value) {
  if (!value) return null;
  const iso = value.replace(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) ([+-]\d{2})(\d{2})$/, '$1T$2$3:$4');
  const date = dayjs(iso);
  return date.isValid() ? date : null;
}

export function formatRelativeTime(value) {
  return parseSandboxTime(value)?.fromNow() || EMPTY_TEXT;
}

export function formatAbsoluteTime(value) {
  return parseSandboxTime(value)?.format('YYYY-MM-DD HH:mm:ss') || EMPTY_TEXT;
}

export function getSandboxTimestamp(value) {
  return parseSandboxTime(value)?.valueOf() ?? null;
}

/**
 * Day.js 的 humanize() 会取近似值，例如将 90 分钟显示为 2 小时。
 * 为精确展示闲置回收阈值，这里选用能整除总秒数的最大时间单位。
 */
export function formatIdleDuration(seconds) {
  if (seconds % 86400 === 0) return i18n.t('{n} 天', { n: seconds / 86400 });
  if (seconds % 3600 === 0) return i18n.t('{n} 小时', { n: seconds / 3600 });
  if (seconds % 60 === 0) return i18n.t('{n} 分钟', { n: seconds / 60 });
  return i18n.t('{n} 秒', { n: seconds });
}

export function formatTimeout(value) {
  return isNil(value) ? EMPTY_TEXT : `${value} s`;
}

/**
 * 镜像名拆成头尾，列表中间省略时仍能看到仓库名和 tag。
 * 仅当最后一个冒号位于最后一个斜杠之后时，才视为 tag，避免把 registry 端口误判为 tag。
 */
export function splitSandboxImage(snapshot) {
  if (!snapshot) return { head: '', tail: '' };
  const lastSlash = snapshot.lastIndexOf('/');
  const digestIndex = snapshot.lastIndexOf('@');
  if (digestIndex > lastSlash) {
    return { head: snapshot.slice(0, digestIndex), tail: snapshot.slice(digestIndex) };
  }
  const lastColon = snapshot.lastIndexOf(':');
  if (lastColon > lastSlash) {
    return { head: snapshot.slice(0, lastColon), tail: snapshot.slice(lastColon) };
  }
  return { head: snapshot, tail: '' };
}
